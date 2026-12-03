"""Small standard-library replacement for the pywin32 calls used by Anfatec."""

from __future__ import annotations

import ctypes
import sys


OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000


def _kernel32():
    if sys.platform != "win32":
        raise OSError("The Anfatec USB driver is available only on Windows")
    library = ctypes.WinDLL("kernel32", use_last_error=True)
    library.CreateFileW.argtypes = (
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
    )
    library.CreateFileW.restype = ctypes.c_void_p
    library.DeviceIoControl.argtypes = (
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_void_p,
    )
    library.DeviceIoControl.restype = ctypes.c_int
    library.CloseHandle.argtypes = (ctypes.c_void_p,)
    library.CloseHandle.restype = ctypes.c_int
    return library


def CreateFile(file_name, desired_access, share_mode, security_attributes,
               creation_disposition, flags_and_attributes, template_file):
    kernel32 = _kernel32()
    handle = kernel32.CreateFileW(
        file_name,
        desired_access,
        share_mode,
        security_attributes,
        creation_disposition,
        flags_and_attributes,
        None if not template_file else ctypes.c_void_p(template_file),
    )
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    return int(handle)


def DeviceIoControl(handle, code, input_buffer, output_size, overlapped=None):
    del overlapped
    kernel32 = _kernel32()
    input_bytes = b"" if input_buffer is None else bytes(input_buffer)
    in_buffer = ctypes.create_string_buffer(input_bytes) if input_bytes else None
    out_buffer = ctypes.create_string_buffer(output_size) if output_size else None
    returned = ctypes.c_uint32(0)
    success = kernel32.DeviceIoControl(
        ctypes.c_void_p(handle),
        code,
        in_buffer,
        len(input_bytes),
        out_buffer,
        output_size,
        ctypes.byref(returned),
        None,
    )
    if not success:
        raise ctypes.WinError(ctypes.get_last_error())
    return b"" if out_buffer is None else out_buffer.raw[:returned.value]


def CloseHandle(handle):
    kernel32 = _kernel32()
    if not kernel32.CloseHandle(ctypes.c_void_p(handle)):
        raise ctypes.WinError(ctypes.get_last_error())

