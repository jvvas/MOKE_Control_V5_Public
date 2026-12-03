r"""Passive Windows reader for the Anfatec USB LockIn 250.

The vendor kernel driver exposes ``\\.\LockIn``.  This adapter opens that
device with zero desired access, reads the existing X/Y sample and status via
IOCTL, and closes the handle.  It deliberately implements no configuration
or write operations.
"""

from __future__ import annotations

from dataclasses import dataclass
import ctypes
import math
import struct
import sys
from typing import Protocol


class AnafatecDriverError(RuntimeError):
    """Raised when the installed Anfatec Windows driver cannot be read."""


def _ctl_code(
    device_type: int,
    access: int,
    function_code: int,
    method: int,
) -> int:
    return (
        (device_type << 16)
        | (access << 14)
        | (function_code << 2)
        | method
    )


FILE_DEVICE_UNKNOWN = 0x22
METHOD_BUFFERED = 0
FILE_ANY_ACCESS = 0
IOCTL_GET_STATUS = _ctl_code(
    FILE_DEVICE_UNKNOWN,
    FILE_ANY_ACCESS,
    0xF02,
    METHOD_BUFFERED,
)
IOCTL_GET_CHANNEL = _ctl_code(
    FILE_DEVICE_UNKNOWN,
    FILE_ANY_ACCESS,
    0xF0D,
    METHOD_BUFFERED,
)


@dataclass(frozen=True)
class AnafatecReading:
    x_V: float
    y_V: float
    r_V: float
    theta_deg: float
    status: int
    overload: bool
    usb_lockin: bool

    def as_dict(self) -> dict[str, float | int | bool]:
        return {
            "X_V": self.x_V,
            "Y_V": self.y_V,
            "R_V": self.r_V,
            "theta_deg": self.theta_deg,
            "status": self.status,
            "overload": self.overload,
            "usb_lockin": self.usb_lockin,
        }


class _AnafatecTransport(Protocol):
    def open(self) -> None: ...

    def read_xy_raw(self) -> tuple[int, int]: ...

    def read_status(self) -> int: ...

    def read_registry_double(self, value_name: str) -> float: ...

    def close(self) -> None: ...


class _WindowsAnafatecTransport:
    DEVICE_PATH = r"\\.\LockIn"
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x80

    def __init__(self, serial_number: str) -> None:
        self.serial_number = str(serial_number)
        self._handle: int | None = None
        self._kernel32: object | None = None

    def open(self) -> None:
        if sys.platform != "win32":
            raise AnafatecDriverError(
                "The Anfatec USB kernel interface is available only on Windows."
            )
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateFileW.argtypes = (
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        )
        kernel32.CreateFileW.restype = ctypes.c_void_p
        kernel32.DeviceIoControl.argtypes = (
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_void_p,
        )
        kernel32.DeviceIoControl.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        kernel32.CloseHandle.restype = ctypes.c_int
        handle = kernel32.CreateFileW(
            self.DEVICE_PATH,
            0,
            0,
            None,
            self.OPEN_EXISTING,
            self.FILE_ATTRIBUTE_NORMAL,
            None,
        )
        invalid_handle = ctypes.c_void_p(-1).value
        if handle in (None, invalid_handle):
            error = ctypes.get_last_error()
            raise AnafatecDriverError(
                f"Cannot open {self.DEVICE_PATH}: {ctypes.WinError(error)}. "
                "Confirm that the Anfatec USB driver is installed and that "
                "the instrument is connected."
            )
        self._kernel32 = kernel32
        self._handle = int(handle)

    def _ioctl(self, code: int, input_bytes: bytes, output_size: int) -> bytes:
        if self._handle is None or self._kernel32 is None:
            raise AnafatecDriverError("Anfatec device is not open.")
        input_buffer = (
            ctypes.create_string_buffer(input_bytes) if input_bytes else None
        )
        output_buffer = ctypes.create_string_buffer(output_size)
        returned = ctypes.c_uint32(0)
        success = self._kernel32.DeviceIoControl(
            ctypes.c_void_p(self._handle),
            code,
            input_buffer,
            len(input_bytes),
            output_buffer,
            output_size,
            ctypes.byref(returned),
            None,
        )
        if not success:
            error = ctypes.get_last_error()
            raise AnafatecDriverError(
                f"Anfatec DeviceIoControl 0x{code:08X} failed: "
                f"{ctypes.WinError(error)}"
            )
        if returned.value != output_size:
            raise AnafatecDriverError(
                f"Anfatec driver returned {returned.value} bytes; "
                f"expected {output_size}."
            )
        return output_buffer.raw[: returned.value]

    def read_xy_raw(self) -> tuple[int, int]:
        response = self._ioctl(IOCTL_GET_CHANNEL, struct.pack("<i", 0), 8)
        return struct.unpack("<ii", response)

    def read_status(self) -> int:
        response = self._ioctl(IOCTL_GET_STATUS, b"", 4)
        return struct.unpack("<i", response)[0]

    def read_registry_double(self, value_name: str) -> float:
        import winreg

        subkey = rf"Software\Anfatec\Lockin\{self.serial_number}"
        access_modes = (
            winreg.KEY_READ | getattr(winreg, "KEY_WOW64_32KEY", 0),
            winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0),
            winreg.KEY_READ,
        )
        last_error: OSError | None = None
        for access in dict.fromkeys(access_modes):
            try:
                with winreg.OpenKey(
                    winreg.HKEY_LOCAL_MACHINE,
                    subkey,
                    0,
                    access,
                ) as key:
                    value, value_type = winreg.QueryValueEx(key, value_name)
                if value_type == winreg.REG_BINARY:
                    if len(value) < 8:
                        raise AnafatecDriverError(
                            f"Registry value {value_name} is too short."
                        )
                    return float(struct.unpack("<d", value[:8])[0])
                if value_type in (winreg.REG_DWORD, winreg.REG_QWORD):
                    return float(value)
                raise AnafatecDriverError(
                    f"Unsupported registry type for {value_name}: {value_type}"
                )
            except FileNotFoundError as exc:
                last_error = exc
        raise AnafatecDriverError(
            f"Anfatec calibration value {value_name!r} was not found at "
            f"HKLM\\{subkey}. Confirm the instrument serial number and vendor "
            "software installation."
        ) from last_error

    def close(self) -> None:
        if self._handle is None or self._kernel32 is None:
            return
        handle = self._handle
        self._handle = None
        if not self._kernel32.CloseHandle(ctypes.c_void_p(handle)):
            error = ctypes.get_last_error()
            raise AnafatecDriverError(
                f"Could not close Anfatec device handle: {ctypes.WinError(error)}"
            )


class AnafatecReadOnlyLockIn250:
    """Read an already configured USB LockIn 250 without changing settings."""

    def __init__(
        self,
        serial_number: str = "DEVICE_SERIAL",
        *,
        hard_gain_V_per_count: float | None = None,
        transport: _AnafatecTransport | None = None,
    ) -> None:
        self.serial_number = str(serial_number)
        self._hard_gain_override = hard_gain_V_per_count
        self._transport = transport
        self._hard_gain_V_per_count: float | None = None
        self.connected = False

    def connect(self) -> str:
        if self.connected:
            return self.identify()
        transport = self._transport or _WindowsAnafatecTransport(
            self.serial_number
        )
        try:
            transport.open()
            gain = (
                float(self._hard_gain_override)
                if self._hard_gain_override is not None
                else transport.read_registry_double("ADScale0")
            )
            if not math.isfinite(gain) or gain == 0:
                raise AnafatecDriverError(
                    f"Invalid Anfatec ADScale0 calibration value: {gain!r}"
                )
            transport.read_status()
        except Exception:
            try:
                transport.close()
            except Exception:
                pass
            raise
        self._transport = transport
        self._hard_gain_V_per_count = gain
        self.connected = True
        return self.identify()

    def identify(self) -> str:
        return f"Anfatec USB LockIn 250 · S/N {self.serial_number} · read-only"

    def read(self) -> AnafatecReading:
        if not self.connected or self._transport is None:
            raise AnafatecDriverError("Anfatec lock-in is not connected.")
        if self._hard_gain_V_per_count is None:
            raise AnafatecDriverError("Anfatec calibration scale is unavailable.")
        raw_x, raw_y = self._transport.read_xy_raw()
        status = self._transport.read_status()
        x_V = raw_x * self._hard_gain_V_per_count
        y_V = raw_y * self._hard_gain_V_per_count
        return AnafatecReading(
            x_V=x_V,
            y_V=y_V,
            r_V=math.hypot(x_V, y_V),
            theta_deg=math.degrees(math.atan2(raw_x, raw_y)),
            status=status,
            overload=bool(status & 0x2),
            usb_lockin=bool(status & 0x10000),
        )

    def read_V(self) -> dict[str, float | int | bool]:
        """Compatibility form used by the original Anfatec wrapper."""

        return self.read().as_dict()

    def disconnect(self) -> None:
        if self._transport is not None:
            self._transport.close()
        self.connected = False

    def __enter__(self) -> "AnafatecReadOnlyLockIn250":
        self.connect()
        return self

    def __exit__(self, *_exc_info: object) -> None:
        self.disconnect()
