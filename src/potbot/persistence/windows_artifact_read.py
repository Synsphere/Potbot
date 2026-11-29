"""Read an existing immutable object through a verified native Windows handle."""

from __future__ import annotations

import ctypes
import ntpath
import os
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import import_module
from pathlib import Path
from typing import BinaryIO


@contextmanager
def artifact_stream(root: Path, path: Path) -> Iterator[BinaryIO]:
    if os.name != "nt":
        raise OSError("Windows artifact handles require Windows")
    msvcrt = import_module("msvcrt")
    native_ctypes = import_module("ctypes")
    native_os = import_module("os")
    from ctypes import wintypes

    if (
        not root.is_absolute()
        or root.resolve(strict=True) != root
        or not path.is_relative_to(root)
        or path.resolve(strict=True) != path
    ):
        raise OSError("Artifact path traverses a link or leaves its registered root")
    kernel = native_ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create.restype = wintypes.HANDLE
    final_name = kernel.GetFinalPathNameByHandleW
    final_name.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    final_name.restype = wintypes.DWORD
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    # OPEN_EXISTING + OPEN_REPARSE_POINT; deny write/delete sharing for the
    # entire read. The caller retains its independent length and SHA-256 check.
    handle = create(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise native_ctypes.WinError(native_ctypes.get_last_error())
    owned = True
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        length = final_name(handle, buffer, len(buffer), 0)
        if not 0 < length < len(buffer):
            raise OSError("Artifact handle has no bounded canonical filename")
        actual = buffer.value
        if actual.startswith("\\\\?\\UNC\\"):
            actual = "\\\\" + actual[8:]
        elif actual.startswith("\\\\?\\"):
            actual = actual[4:]
        if ntpath.normcase(actual) != ntpath.normcase(str(path)):
            raise OSError("Artifact handle resolves outside its exact registered path")
        descriptor = msvcrt.open_osfhandle(int(handle), os.O_RDONLY | native_os.O_BINARY)
        owned = False  # The descriptor now owns the kernel handle.
        with os.fdopen(descriptor, "rb") as stream:
            os.set_inheritable(stream.fileno(), False)
            attributes = getattr(os.fstat(stream.fileno()), "st_file_attributes", 0)
            if attributes & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
                raise OSError("Artifact handle is a reparse point")
            yield stream
    finally:
        if owned:
            close(handle)
