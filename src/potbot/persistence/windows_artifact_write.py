"""Local NTFS immutable publication through pinned, non-reparse native handles.

A directory-relative NtCreateFile opens just one component at a time. No
recursive pathlib mkdir, path-based replace, or deletion by pathname is used.
Unsupported volumes/API semantics fail closed. The private storage root must
still be ACL-protected against writers outside the owning service.
"""

from __future__ import annotations

import ctypes
import hashlib
import ntpath
import os
import re
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from ctypes import wintypes
from importlib import import_module
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

_FILE_READ_ATTRIBUTES = 0x80
_FILE_TRAVERSE = 0x20
_FILE_LIST_DIRECTORY = 1
_SYNCHRONIZE = 0x100000
_DELETE = 0x10000
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_SHARE_READ = 1
_SHARE_WRITE = 2  # Never SHARE_DELETE: the opened directory cannot move.
_FILE_OPEN = 1
_FILE_CREATE = 2
_FILE_DIRECTORY_FILE = 1
_FILE_WRITE_THROUGH = 2
_FILE_SYNCHRONOUS_IO_NONALERT = 0x20
_FILE_NON_DIRECTORY_FILE = 0x40
_FILE_OPEN_REPARSE_POINT = 0x00200000
_OBJ_CASE_INSENSITIVE = 0x40
_OBJ_DONT_REPARSE = 0x1000
_FILE_ATTRIBUTE_NORMAL = 0x80
_FILE_ATTRIBUTE_DIRECTORY = 0x10
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_FILE_ATTRIBUTE_TAG_INFO = 9
_FILE_RENAME_INFORMATION = 10
_FILE_DISPOSITION_INFO = 4
_FILE_TYPE_DISK = 1
_COLLISION = {80, 183}
_SHARING = {32, 33}
_MISSING = {2, 3}
_BLOCK = 1024 * 1024
_DIRECTORY_ACCESS = _FILE_READ_ATTRIBUTES | _FILE_TRAVERSE | _FILE_LIST_DIRECTORY | _SYNCHRONIZE


class _UnicodeString(ctypes.Structure):
    _fields_ = [
        ("Length", ctypes.c_ushort),
        ("MaximumLength", ctypes.c_ushort),
        ("Buffer", ctypes.c_void_p),
    ]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [
        ("Length", wintypes.ULONG),
        ("RootDirectory", wintypes.HANDLE),
        ("ObjectName", ctypes.POINTER(_UnicodeString)),
        ("Attributes", wintypes.ULONG),
        ("SecurityDescriptor", ctypes.c_void_p),
        ("SecurityQualityOfService", ctypes.c_void_p),
    ]


class _IOStatusBlock(ctypes.Structure):
    _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_size_t)]


class _AttributeTag(ctypes.Structure):
    _fields_ = [("FileAttributes", wintypes.DWORD), ("ReparseTag", wintypes.DWORD)]


class _RenameInfo(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("RootDirectory", wintypes.HANDLE),
        ("FileNameLength", wintypes.DWORD),
        ("FileName", wintypes.WCHAR * 1),
    ]


def _component(value: str) -> None:
    # Never pass an alternate stream, multiple components, DOS device name or
    # Win32-normalized trailing characters into the native name parser.
    if (
        not value
        or value in {".", ".."}
        or value.endswith((".", " "))
        or any(c in value for c in '\\/:*?"<>|')
        or any(ord(c) < 32 for c in value)
        or value.split(".", 1)[0].upper()
        in {"CON", "PRN", "AUX", "NUL", *(f"{p}{n}" for p in ("COM", "LPT") for n in range(1, 10))}
    ):
        raise OSError("Artifact path component is not a single ordinary filename")


def _volume_parts(path: Path) -> tuple[str, tuple[str, ...]]:
    if not path.is_absolute() or not re.fullmatch(r"[A-Za-z]:\\", path.anchor):
        raise OSError("Windows artifact publication requires a local drive path")
    parts = path.parts[1:]
    for part in parts:
        _component(part)
    return path.anchor, parts


def _error(code: int | None = None) -> OSError:
    native = import_module("ctypes")
    return cast(OSError, native.WinError(native.get_last_error() if code is None else code))


class _Native:
    def __init__(self) -> None:
        if os.name != "nt":
            raise OSError("Windows native artifact publication requires Windows")
        native = import_module("ctypes")
        kernel = native.WinDLL("kernel32", use_last_error=True)
        ntdll = native.WinDLL("ntdll")

        def bind(lib: Any, name: str, arguments: list[Any], returns: Any) -> Any:
            fn = getattr(lib, name)
            fn.argtypes = arguments
            fn.restype = returns
            return fn

        h, d, p = wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p
        self.create = bind(kernel, "CreateFileW", [wintypes.LPCWSTR, d, d, p, d, d, h], h)
        self._close = bind(kernel, "CloseHandle", [h], wintypes.BOOL)
        self.final_name = bind(kernel, "GetFinalPathNameByHandleW", [h, wintypes.LPWSTR, d, d], d)
        self.info = bind(
            kernel, "GetFileInformationByHandleEx", [h, ctypes.c_int, p, d], wintypes.BOOL
        )
        self.set_info = bind(
            kernel, "SetFileInformationByHandle", [h, ctypes.c_int, p, d], wintypes.BOOL
        )
        self.file_type = bind(kernel, "GetFileType", [h], d)
        self.drive_type = bind(kernel, "GetDriveTypeW", [wintypes.LPCWSTR], d)
        self.volume_info = bind(
            kernel,
            "GetVolumeInformationW",
            [wintypes.LPCWSTR, wintypes.LPWSTR, d, p, p, p, wintypes.LPWSTR, d],
            wintypes.BOOL,
        )
        self.flush = bind(kernel, "FlushFileBuffers", [h], wintypes.BOOL)
        self.write = bind(kernel, "WriteFile", [h, p, d, ctypes.POINTER(d), p], wintypes.BOOL)
        self.read = bind(kernel, "ReadFile", [h, p, d, ctypes.POINTER(d), p], wintypes.BOOL)
        self.nt_create = bind(
            ntdll,
            "NtCreateFile",
            [
                ctypes.POINTER(h),
                d,
                ctypes.POINTER(_ObjectAttributes),
                ctypes.POINTER(_IOStatusBlock),
                p,
                d,
                d,
                d,
                d,
                p,
                d,
            ],
            ctypes.c_int32,
        )
        self.nt_set = bind(
            ntdll,
            "NtSetInformationFile",
            [h, ctypes.POINTER(_IOStatusBlock), p, d, ctypes.c_int],
            ctypes.c_int32,
        )
        self.nt_error = bind(ntdll, "RtlNtStatusToDosError", [ctypes.c_int32], d)

    def close(self, handle: int) -> None:
        if not self._close(handle):
            raise _error()

    def volume(self, anchor: str) -> int:
        filesystem = ctypes.create_unicode_buffer(32)
        if (
            self.drive_type(anchor) != 3
            or not self.volume_info(anchor, None, 0, None, None, None, filesystem, len(filesystem))
            or filesystem.value.upper() != "NTFS"
        ):
            raise OSError("Windows immutable publication requires a local fixed NTFS volume")
        handle = self.create(
            anchor,
            _DIRECTORY_ACCESS,
            _SHARE_READ | _SHARE_WRITE,
            None,
            3,
            0x02000000 | 0x00200000,
            None,
        )
        if handle == ctypes.c_void_p(-1).value:
            raise _error()
        if handle is None:
            raise OSError("Artifact volume handle unavailable")
        return int(handle)

    def relative(
        self,
        directory: int,
        name: str,
        *,
        access: int,
        sharing: int,
        disposition: int,
        options: int,
    ) -> int:
        _component(name)
        body = name.encode("utf-16-le")
        buffer = ctypes.create_unicode_buffer(name)
        native_name = _UnicodeString(len(body), len(body) + 2, ctypes.addressof(buffer))
        attrs = _ObjectAttributes(
            ctypes.sizeof(_ObjectAttributes),
            directory,
            ctypes.pointer(native_name),
            _OBJ_CASE_INSENSITIVE | _OBJ_DONT_REPARSE,
            None,
            None,
        )
        handle, status = wintypes.HANDLE(), _IOStatusBlock()
        result = self.nt_create(
            ctypes.byref(handle),
            access,
            ctypes.byref(attrs),
            ctypes.byref(status),
            None,
            _FILE_ATTRIBUTE_NORMAL,
            sharing,
            disposition,
            options | _FILE_SYNCHRONOUS_IO_NONALERT,
            None,
            0,
        )
        if result != 0:
            raise _error(int(self.nt_error(result)))
        if not handle.value:
            raise OSError("Artifact relative handle unavailable")
        return int(handle.value)

    def check(self, handle: int, path: Path, *, directory: bool) -> None:
        tag = _AttributeTag()
        if not self.info(handle, _FILE_ATTRIBUTE_TAG_INFO, ctypes.byref(tag), ctypes.sizeof(tag)):
            raise _error()
        if (
            tag.FileAttributes & _FILE_ATTRIBUTE_REPARSE_POINT
            or bool(tag.FileAttributes & _FILE_ATTRIBUTE_DIRECTORY) != directory
            or self.file_type(handle) != _FILE_TYPE_DISK
        ):
            raise OSError("Artifact handle has an unexpected type or reparse point")
        result = ctypes.create_unicode_buffer(32768)
        length = self.final_name(handle, result, len(result), 0)
        if not 0 < length < len(result):
            raise OSError("Artifact handle has no bounded canonical filename")
        actual = result.value
        if actual.startswith("\\\\?\\"):
            actual = actual[4:]
        if ntpath.normcase(actual) != ntpath.normcase(str(path)):
            raise OSError("Artifact handle resolves outside its registered pathname")

    def open_directory(self, parent: int, name: str, *, create: bool) -> int:
        args = dict(access=_DIRECTORY_ACCESS, sharing=_SHARE_READ | _SHARE_WRITE)
        try:
            return self.relative(
                parent, name, disposition=_FILE_OPEN, options=_FILE_OPEN_REPARSE_POINT, **args
            )
        except OSError as error:
            if not create or getattr(error, "winerror", None) not in _MISSING:
                raise
        # Exclusive create: never follows an already existing final component.
        try:
            return self.relative(
                parent, name, disposition=_FILE_CREATE, options=_FILE_DIRECTORY_FILE, **args
            )
        except OSError as error:
            if getattr(error, "winerror", None) not in _COLLISION:
                raise
            return self.relative(
                parent, name, disposition=_FILE_OPEN, options=_FILE_OPEN_REPARSE_POINT, **args
            )

    def rename(self, file: int, directory: int, name: str) -> None:
        _component(name)
        encoded = name.encode("utf-16-le")
        size = ctypes.sizeof(_RenameInfo) + len(encoded) + 2
        buf = ctypes.create_string_buffer(size)
        info = _RenameInfo.from_buffer(buf)
        info.Flags = 0  # ReplaceIfExists = FALSE; no POSIX replace semantics.
        info.RootDirectory = directory
        info.FileNameLength = len(encoded)
        ctypes.memmove(ctypes.addressof(buf) + _RenameInfo.FileName.offset, encoded, len(encoded))
        status = _IOStatusBlock()
        result = self.nt_set(file, ctypes.byref(status), buf, size, _FILE_RENAME_INFORMATION)
        if result != 0:
            raise _error(int(self.nt_error(result)))

    def discard(self, file: int) -> None:
        remove = ctypes.c_ubyte(1)  # FILE_DISPOSITION_INFO.DeleteFile (BOOLEAN)
        if not self.set_info(
            file, _FILE_DISPOSITION_INFO, ctypes.byref(remove), ctypes.sizeof(remove)
        ):
            raise _error()

    def write_all(self, file: int, data: bytes) -> None:
        for offset in range(0, len(data), _BLOCK):
            block = data[offset : offset + _BLOCK]
            size = wintypes.DWORD()
            payload = ctypes.create_string_buffer(block)
            if not self.write(file, payload, len(block), ctypes.byref(size), None):
                raise _error()
            if size.value != len(block):
                raise OSError("Artifact native write was incomplete")
        if not self.flush(file):
            raise _error()

    def verify(self, directory: int, name: str, path: Path, digest: str, length: int) -> None:
        # A competing identical writer may have renamed its exclusive handle
        # but not yet closed it. Retry only this read, never repeat publication.
        for attempt in range(20):
            try:
                handle = self.relative(
                    directory,
                    name,
                    access=_GENERIC_READ | _SYNCHRONIZE,
                    sharing=_SHARE_READ,
                    disposition=_FILE_OPEN,
                    options=_FILE_OPEN_REPARSE_POINT | _FILE_NON_DIRECTORY_FILE,
                )
                break
            except OSError as error:
                if getattr(error, "winerror", None) not in _SHARING or attempt == 19:
                    raise
                time.sleep(0.025)
        try:
            self.check(handle, path, directory=False)
            observed, size = hashlib.sha256(), 0
            block, count = ctypes.create_string_buffer(_BLOCK), wintypes.DWORD()
            while True:
                if not self.read(handle, block, _BLOCK, ctypes.byref(count), None):
                    raise _error()
                if count.value == 0:
                    break
                size += count.value
                if size > length:
                    raise OSError("Artifact readback exceeds expected length")
                observed.update(block.raw[: count.value])
            if size != length or observed.hexdigest() != digest:
                raise OSError("Artifact readback does not match expected identity")
            self.check(handle, path, directory=False)
        finally:
            self.close(handle)


@contextmanager
def _pinned_directory(native: _Native, path: Path, *, create: bool) -> Iterator[int]:
    anchor, parts = _volume_parts(path)
    with ExitStack() as stack:
        current_path = Path(anchor)
        handle = native.volume(anchor)
        stack.callback(native.close, handle)
        native.check(handle, current_path, directory=True)
        for part in parts:
            current_path = current_path / part
            handle = native.open_directory(handle, part, create=create)
            stack.callback(native.close, handle)
            native.check(handle, current_path, directory=True)
        yield handle


def ensure_directory(root: Path, *, create: bool) -> None:
    with _pinned_directory(_Native(), root, create=create):
        pass


def publish_immutable(root: Path, locator: str, data: bytes, digest: str) -> None:
    parts = locator.split("/")
    for part in parts:
        _component(part)
    if not parts or parts[-1] != digest:
        raise OSError("Artifact locator does not match the content digest")
    destination = root.joinpath(*parts)
    native = _Native()
    with _pinned_directory(native, destination.parent, create=True) as directory:
        pending = ".pending-" + uuid4().hex
        handle = native.relative(
            directory,
            pending,
            access=_GENERIC_READ | _GENERIC_WRITE | _DELETE | _SYNCHRONIZE,
            sharing=0,
            disposition=_FILE_CREATE,
            options=_FILE_NON_DIRECTORY_FILE | _FILE_OPEN_REPARSE_POINT | _FILE_WRITE_THROUGH,
        )
        renamed = False
        try:
            native.check(handle, destination.parent / pending, directory=False)
            native.write_all(handle, data)
            native.check(directory, destination.parent, directory=True)
            try:
                native.rename(handle, directory, destination.name)
                renamed = True
            except OSError as error:
                if getattr(error, "winerror", None) not in _COLLISION | _SHARING:
                    raise
                # Only independent readback can accept an already present object.
            if renamed:
                native.check(handle, destination, directory=False)
                if not native.flush(handle):
                    raise _error()
        finally:
            try:
                if not renamed:
                    native.check(handle, destination.parent / pending, directory=False)
                    native.discard(handle)  # exact handle; never unlink a replacement.
            finally:
                native.close(handle)
        native.verify(directory, destination.name, destination, digest, len(data))
