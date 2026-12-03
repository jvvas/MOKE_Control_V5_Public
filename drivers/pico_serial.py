"""Cross-platform host driver for the MOKE Raspberry Pi Pico controller.

The driver uses newline-delimited JSON over USB CDC serial. Connecting does
not move the motor, change relay state, or perform any other hardware action.
Commands are never retried automatically because repeating a motion or relay
command could be unsafe.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import threading
import time
from typing import Any, Callable


PROTOCOL_VERSION = 1
DEFAULT_BAUDRATE = 115_200
DEFAULT_TIMEOUT_S = 2.0
DEFAULT_MOTOR_STEP_DELAY_MS = 2.0
SERIAL_OPEN_SETTLE_S = 0.25
MAX_RESPONSE_BYTES = 16_384
RASPBERRY_PI_USB_VID = 0x2E8A
MICROPYTHON_STARTUP_PREFIXES = (
    "MPY: soft reboot",
    "soft reboot",
    "raw REPL; CTRL-B to exit",
    "MicroPython ",
    'Type "help()" for more information.',
)
MICROPYTHON_CONTROL_CHARACTERS = "\x00\x01\x02\x03\x04"


class PicoError(Exception):
    """Base class for Pico driver errors."""


class PicoDependencyError(PicoError):
    """Raised when an optional host dependency is unavailable."""


class PicoConnectionError(PicoError):
    """Raised when the Pico cannot be found, opened, or written to."""


class PicoTimeoutError(PicoError):
    """Raised when the Pico does not return a complete response in time."""


class PicoProtocolError(PicoError):
    """Raised when a response does not follow the agreed protocol."""


class PicoCommandError(PicoError):
    """Raised when the Pico rejects a valid command."""

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


@dataclass(frozen=True)
class PicoPort:
    """Relevant metadata for a candidate Pico serial port."""

    device: str
    description: str
    hwid: str
    vid: int | None = None
    pid: int | None = None
    serial_number: str | None = None


def _load_pyserial() -> Any:
    try:
        import serial
    except ImportError as exc:
        raise PicoDependencyError(
            "pyserial is required for Pico communication; install it with "
            "'python -m pip install pyserial'."
        ) from exc
    return serial


def discover_pico_ports() -> list[PicoPort]:
    """Return USB serial ports that look like Raspberry Pi Pico devices.

    Discovery is deliberately conservative. An explicit port can always be
    supplied to :class:`PicoSerial` when USB metadata is unavailable.
    """

    _load_pyserial()
    from serial.tools import list_ports

    candidates: list[PicoPort] = []
    for port in list_ports.comports():
        description = port.description or ""
        searchable = " ".join(
            part
            for part in (description, port.manufacturer, port.product, port.hwid)
            if part
        ).lower()
        looks_like_pico = (
            port.vid == RASPBERRY_PI_USB_VID
            or "raspberry pi pico" in searchable
            or "micropython" in searchable
            or "rp2040" in searchable
            or "rp2350" in searchable
        )
        if looks_like_pico:
            candidates.append(
                PicoPort(
                    device=port.device,
                    description=description,
                    hwid=port.hwid or "",
                    vid=port.vid,
                    pid=port.pid,
                    serial_number=port.serial_number,
                )
            )
    return candidates


class PicoSerial:
    """Synchronous USB serial client for the MOKE Pico firmware."""

    def __init__(
        self,
        port: str | None = None,
        *,
        baudrate: int = DEFAULT_BAUDRATE,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        write_timeout_s: float | None = None,
        serial_factory: Callable[..., Any] | None = None,
    ) -> None:
        if baudrate <= 0:
            raise ValueError("baudrate must be positive")
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        if write_timeout_s is not None and write_timeout_s <= 0:
            raise ValueError("write_timeout_s must be positive")

        self.port = port
        self.baudrate = baudrate
        self.timeout_s = float(timeout_s)
        self.write_timeout_s = (
            float(write_timeout_s) if write_timeout_s is not None else self.timeout_s
        )
        self._serial_factory = serial_factory
        self._serial: Any = None
        self._next_request_id = 1
        self._request_lock = threading.Lock()

    @property
    def is_connected(self) -> bool:
        return self._serial is not None and bool(
            getattr(self._serial, "is_open", True)
        )

    def connect(self) -> PicoSerial:
        """Open the serial port without issuing a hardware command."""

        if self.is_connected:
            return self

        selected_port = self.port
        if selected_port is None:
            candidates = discover_pico_ports()
            if not candidates:
                raise PicoConnectionError(
                    "No Raspberry Pi Pico serial port was found. Specify the port "
                    "explicitly if USB metadata is unavailable."
                )
            if len(candidates) > 1:
                devices = ", ".join(port.device for port in candidates)
                raise PicoConnectionError(
                    f"Multiple Pico serial ports were found ({devices}); select one "
                    "explicitly."
                )
            selected_port = candidates[0].device

        factory = self._serial_factory
        if factory is None:
            factory = _load_pyserial().Serial

        try:
            serial_connection = factory(
                port=selected_port,
                baudrate=self.baudrate,
                timeout=self.timeout_s,
                write_timeout=self.write_timeout_s,
            )
            reset_input_buffer = getattr(serial_connection, "reset_input_buffer", None)
            if callable(reset_input_buffer):
                # USB CDC data produced by mpremote's reset can arrive shortly
                # after the port opens. No command has been sent yet, so it is
                # safe to let that stale output arrive and then discard it.
                if self._serial_factory is None:
                    time.sleep(SERIAL_OPEN_SETTLE_S)
                reset_input_buffer()
        except Exception as exc:
            raise PicoConnectionError(
                f"Could not open Pico serial port {selected_port!r}: {exc}"
            ) from exc

        self.port = selected_port
        self._serial = serial_connection
        return self

    def disconnect(self) -> None:
        """Close the serial port. This does not issue a hardware command."""

        if self._serial is None:
            return
        serial_connection = self._serial
        self._serial = None
        if getattr(serial_connection, "is_open", True):
            serial_connection.close()

    def __enter__(self) -> PicoSerial:
        return self.connect()

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.disconnect()

    def request(
        self,
        command: str,
        *,
        _response_timeout_s: float | None = None,
        **parameters: Any,
    ) -> dict[str, Any]:
        """Send one command and return its result object.

        Requests are serialized so that response IDs cannot be mixed between
        host threads. No command is automatically retried.
        """

        if not self.is_connected:
            raise PicoConnectionError("Pico is not connected")
        if not isinstance(command, str) or not command.strip():
            raise ValueError("command must be a non-empty string")

        with self._request_lock:
            request_id = self._next_request_id
            self._next_request_id += 1
            payload = {
                "protocol": PROTOCOL_VERSION,
                "id": request_id,
                "command": command,
                "parameters": parameters,
            }
            encoded = (
                json.dumps(payload, separators=(",", ":"), allow_nan=False) + "\n"
            ).encode("utf-8")

            try:
                self._serial.write(encoded)
                self._serial.flush()
            except Exception as exc:
                raise PicoConnectionError(
                    f"Failed to write command {command!r} to the Pico: {exc}"
                ) from exc

            response = self._read_response(timeout_s=_response_timeout_s)
            self._validate_response(response, request_id)

            if not response["ok"]:
                error = response.get("error")
                if not isinstance(error, dict):
                    raise PicoProtocolError("Failed response has no error object")
                message = error.get("message", "Pico command failed")
                code = error.get("code")
                raise PicoCommandError(
                    str(message), code=str(code) if code is not None else None,
                    details=error.get("details"),
                )

            result = response.get("result", {})
            if not isinstance(result, dict):
                raise PicoProtocolError("Successful response result must be an object")
            return result

    def _read_response(self, *, timeout_s: float | None = None) -> dict[str, Any]:
        effective_timeout_s = self.timeout_s if timeout_s is None else timeout_s
        deadline = time.monotonic() + effective_timeout_s
        while time.monotonic() < deadline:
            try:
                raw = self._serial.readline()
            except Exception as exc:
                raise PicoConnectionError(f"Failed to read from the Pico: {exc}") from exc

            if not raw:
                continue
            if len(raw) > MAX_RESPONSE_BYTES:
                raise PicoProtocolError("Pico response exceeds the maximum line length")
            if not raw.endswith(b"\n"):
                raise PicoProtocolError("Pico returned an incomplete response line")
            try:
                decoded = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise PicoProtocolError("Pico returned invalid JSON") from exc
            try:
                response = json.loads(decoded)
            except json.JSONDecodeError as exc:
                stripped = decoded.strip().lstrip(MICROPYTHON_CONTROL_CHARACTERS)
                if not stripped or stripped.startswith(MICROPYTHON_STARTUP_PREFIXES):
                    continue
                preview = decoded.strip()[:200]
                raise PicoProtocolError(
                    f"Pico returned invalid JSON: {preview!r}"
                ) from exc
            if not isinstance(response, dict):
                raise PicoProtocolError("Pico response must be a JSON object")
            return response

        raise PicoTimeoutError(
            f"Pico did not respond within {effective_timeout_s:.3f} seconds"
        )

    @staticmethod
    def _validate_response(response: dict[str, Any], request_id: int) -> None:
        if response.get("protocol") != PROTOCOL_VERSION:
            raise PicoProtocolError("Pico protocol version does not match the host")
        if response.get("id") != request_id:
            raise PicoProtocolError(
                f"Expected response ID {request_id}, received {response.get('id')!r}"
            )
        if not isinstance(response.get("ok"), bool):
            raise PicoProtocolError("Pico response must contain a boolean 'ok' field")

    def ping(self) -> dict[str, Any]:
        return self.request("system.ping")

    def status(self) -> dict[str, Any]:
        return self.request("system.status")

    def firmware_version(self) -> dict[str, Any]:
        return self.request("system.version")

    def read_angle(self) -> dict[str, Any]:
        return self.request("encoder.read")

    def encoder_status(self) -> dict[str, Any]:
        return self.request("encoder.status")

    def set_led(self, enabled: bool) -> dict[str, Any]:
        """Switch the Pico's onboard LED on or off."""

        if not isinstance(enabled, bool):
            raise TypeError("enabled must be True or False")
        return self.request("led.set", enabled=enabled)

    def blink_led(self, duration_ms: int = 500) -> dict[str, Any]:
        """Switch the onboard LED on briefly, then switch it off."""

        if isinstance(duration_ms, bool) or not isinstance(duration_ms, int):
            raise TypeError("duration_ms must be an integer")
        if not 1 <= duration_ms <= 10_000:
            raise ValueError("duration_ms must be between 1 and 10000")
        return self.request("led.blink", duration_ms=duration_ms)

    def move_steps(self, steps: int, *, step_delay_ms: float | None = None) -> dict[str, Any]:
        if isinstance(steps, bool) or not isinstance(steps, int):
            raise TypeError("steps must be an integer")
        parameters: dict[str, Any] = {"steps": steps}
        effective_delay_ms = DEFAULT_MOTOR_STEP_DELAY_MS
        if step_delay_ms is not None:
            if isinstance(step_delay_ms, bool) or not isinstance(
                step_delay_ms, (int, float)
            ):
                raise TypeError("step_delay_ms must be a number")
            if step_delay_ms <= 0:
                raise ValueError("step_delay_ms must be positive")
            effective_delay_ms = float(step_delay_ms)
            parameters["step_delay_ms"] = effective_delay_ms
        expected_motion_s = abs(steps) * effective_delay_ms / 1000.0
        response_timeout_s = max(
            self.timeout_s,
            expected_motion_s + self.timeout_s,
        )
        return self.request(
            "motor.move_steps",
            _response_timeout_s=response_timeout_s,
            **parameters,
        )

    def motor_status(self) -> dict[str, Any]:
        return self.request("motor.status")

    def stop_motor(self) -> dict[str, Any]:
        return self.request("motor.stop")

    def release_motor(self) -> dict[str, Any]:
        return self.request("motor.release")

    def relay_status(self) -> dict[str, Any]:
        return self.request("relay.status")

    def set_polarity(
        self, polarity: str, *, current_is_zero: bool = False
    ) -> dict[str, Any]:
        normalized = polarity.strip().lower()
        if normalized not in {"positive", "negative"}:
            raise ValueError("polarity must be 'positive' or 'negative'")
        if current_is_zero is not True:
            raise ValueError(
                "current_is_zero=True is required before changing relay polarity"
            )
        return self.request(
            "relay.set_polarity",
            polarity=normalized,
            current_is_zero=True,
        )

    def abort(self) -> dict[str, Any]:
        return self.request("system.abort")


def main() -> int:
    """Run a read-only communication check when executed as a script."""

    import argparse

    parser = argparse.ArgumentParser(
        description="Test communication with the MOKE Raspberry Pi Pico."
    )
    parser.add_argument(
        "--port",
        help="Serial port to use, for example COM4 or /dev/cu.usbmodem1101.",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List detected Pico serial ports without opening one.",
    )
    args = parser.parse_args()

    try:
        if args.list:
            ports = discover_pico_ports()
            if not ports:
                print("No Pico serial ports detected.")
                return 1
            for port in ports:
                print(f"{port.device}: {port.description} [{port.hwid}]")
            return 0

        with PicoSerial(port=args.port) as pico:
            print(f"Connected to {pico.port}")
            print("Ping:", json.dumps(pico.ping(), sort_keys=True))
            print(
                "Firmware:",
                json.dumps(pico.firmware_version(), sort_keys=True),
            )
            print("Status:", json.dumps(pico.status(), sort_keys=True))
        print("Communication test completed successfully.")
        return 0
    except PicoError as exc:
        print(f"Pico communication test failed: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
