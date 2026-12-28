"""Bounded local HTTP over the exact verified Windows TCP connection.

No bytes are sent until the server-side established tuple belongs to the
pinned live process incarnation. No redirects, reconnects, proxies or user
content. The trusted manager must publish the owner pin; a caller cannot infer
ownership merely from a listener response.
"""

from __future__ import annotations

import ctypes
import hashlib
import http.client
import io
import json
import math
import os
import re
import socket
import struct
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.routing_resources import ProbeDeferred
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import LocalOllamaRunner
from potbot.models.providers.ollama_cpu import _profile_options
from potbot.models.providers.protocols import parse_json

_SHA = re.compile(r"[0-9a-f]{64}")
_TAG = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*:[A-Za-z0-9_-][A-Za-z0-9_.-]*")
_MAX_TABLE = 16 * 1024 * 1024
_MAX_IMAGE = 512 * 1024 * 1024
_HEADER_OVERHEAD = 128 * 1024


@dataclass(frozen=True, slots=True)
class ModelPin:
    model: str
    manifest: str
    generation: LocalGenerationProfile

    def __post_init__(self) -> None:
        if (
            not _TAG.fullmatch(self.model)
            or not _SHA.fullmatch(self.manifest)
            or re.search(r"[:/-]cloud(?:$|[-:])", self.model.lower())
        ):
            raise InvalidInputError("Invalid owner model pin")


@dataclass(frozen=True, slots=True)
class OwnerPin:
    runner: LocalOllamaRunner
    pid: int
    creation_ticks: int
    binary: Path
    binary_sha256: str
    manager_nonce: str
    store_profile_sha256: str
    models: tuple[ModelPin, ...]

    def __post_init__(self) -> None:
        if (
            type(self.pid) is not int
            or self.pid <= 0
            or type(self.creation_ticks) is not int
            or self.creation_ticks <= 0
            or not self.binary.is_absolute()
            or not _SHA.fullmatch(self.binary_sha256)
            or not _SHA.fullmatch(self.manager_nonce)
            or not _SHA.fullmatch(self.store_profile_sha256)
            or not self.models
            or len(self.models) > 128
            or len({m.model for m in self.models}) != len(self.models)
        ):
            raise InvalidInputError("Invalid managed process incarnation")
        for model in self.models:
            # Reject a profile for the wrong device before any network work.
            if self.runner.device == "cpu" and (
                model.generation.gpu_layers is not None
                or model.generation.minimum_vram_fraction is not None
            ):
                raise InvalidInputError("Invalid managed CPU generation pin")
            if self.runner.device == "gpu" and (
                model.generation.gpu_layers is None
                or model.generation.minimum_vram_fraction is None
            ):
                raise InvalidInputError("Invalid managed GPU generation pin")

    @property
    def identity(self) -> str:
        return content_hash(
            [
                self.runner.to_dict(),
                self.pid,
                self.creation_ticks,
                os.path.normcase(str(self.binary)),
                self.binary_sha256,
                self.manager_nonce,
                self.store_profile_sha256,
                sorted((m.model, m.manifest, m.generation.to_dict()) for m in self.models),
            ]
        )


class _FileTime(ctypes.Structure):
    _fields_ = [("low", ctypes.c_uint32), ("high", ctypes.c_uint32)]


class _TcpRow(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_uint32)
        for name in ("state", "local_address", "local_port", "remote_address", "remote_port", "pid")
    ]


def _address(value: int) -> str:
    return socket.inet_ntoa(struct.pack("<I", value))


def _server_pid(raw: bytes, client: tuple[str, int], server: tuple[str, int]) -> int:
    if len(raw) < 4 or len(raw) > _MAX_TABLE:
        raise ProbeDeferred("owner_tcp_table_invalid")
    count = struct.unpack_from("<I", raw)[0]
    row_size = ctypes.sizeof(_TcpRow)
    if count > (len(raw) - 4) // row_size:
        raise ProbeDeferred("owner_tcp_table_invalid")
    matches = []
    for index in range(count):
        row = _TcpRow.from_buffer_copy(raw, 4 + index * row_size)
        if (
            row.state == 5
            and (_address(row.local_address), socket.ntohs(row.local_port & 0xFFFF)) == server
            and (_address(row.remote_address), socket.ntohs(row.remote_port & 0xFFFF)) == client
        ):
            matches.append(int(row.pid))
    if len(matches) != 1 or matches[0] <= 0:
        raise ProbeDeferred("owner_established_tuple_unverified")
    return matches[0]


def _tcp_table() -> bytes:
    api = ctypes.WinDLL("iphlpapi", use_last_error=True).GetExtendedTcpTable
    api.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_int,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
    ]
    api.restype = ctypes.c_uint32
    size = ctypes.c_uint32(0)
    # AF_INET, TCP_TABLE_OWNER_PID_ALL. Never inspect another host.
    status = api(None, ctypes.byref(size), False, socket.AF_INET, 5, 0)
    for _ in range(3):
        if status != 122 or not 4 <= size.value <= _MAX_TABLE:
            break
        raw = ctypes.create_string_buffer(size.value)
        status = api(raw, ctypes.byref(size), False, socket.AF_INET, 5, 0)
        if status == 0 and 4 <= size.value <= len(raw):
            return raw.raw[: size.value]
    raise ProbeDeferred("owner_tcp_table_unavailable")


def _digest(path: Path) -> str:
    if not path.is_file() or not 0 < path.stat().st_size <= _MAX_IMAGE:
        raise ProbeDeferred("owner_binary_invalid")
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


@contextmanager
def _process(pid: int) -> Iterator[tuple[int, Path, Callable[[], bool]]]:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_process = kernel.OpenProcess
    open_process.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    open_process.restype = ctypes.c_void_p
    close = kernel.CloseHandle
    close.argtypes = [ctypes.c_void_p]
    close.restype = ctypes.c_int
    wait = kernel.WaitForSingleObject
    wait.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    wait.restype = ctypes.c_uint32
    times = kernel.GetProcessTimes
    times.argtypes = [ctypes.c_void_p, *([ctypes.POINTER(_FileTime)] * 4)]
    times.restype = ctypes.c_int
    image = kernel.QueryFullProcessImageNameW
    image.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    image.restype = ctypes.c_int
    handle = open_process(0x1000 | 0x00100000, False, pid)
    if not handle:
        raise ProbeDeferred("owner_process_unavailable")
    try:
        values = [_FileTime() for _ in range(4)]
        chars = ctypes.c_uint32(32768)
        path = ctypes.create_unicode_buffer(chars.value)
        if (
            wait(handle, 0) != 0x102
            or not times(handle, *(ctypes.byref(v) for v in values))
            or not image(handle, 0, path, ctypes.byref(chars))
        ):
            raise ProbeDeferred("owner_process_unverified")
        birth = (values[0].high << 32) | values[0].low
        yield birth, Path(path.value).resolve(strict=True), lambda: wait(handle, 0) == 0x102
    finally:
        close(handle)


def _remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise ProbeDeferred("owner_transport_deadline")
    return seconds


class _DeadlineRaw(io.RawIOBase):
    """Every actual receive checks the same monotonic absolute deadline."""

    def __init__(
        self, sock: socket.socket, deadline: float, maximum: int, cancelled: Callable[[], bool]
    ):
        super().__init__()
        self.sock, self.deadline, self.maximum = sock, deadline, maximum
        self.cancelled = cancelled
        self.total = 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        while True:
            if self.cancelled():
                raise ProbeDeferred("owner_transport_cancelled")
            self.sock.settimeout(min(1.0, _remaining(self.deadline)))
            try:
                count = self.sock.recv_into(buffer)
                break
            except TimeoutError:
                continue
        self.total += count
        if self.total > self.maximum:
            raise ProbeDeferred("owner_transport_response_limit")
        return count


class _DeadlineSocket:
    def __init__(
        self, sock: socket.socket, deadline: float, maximum: int, cancelled: Callable[[], bool]
    ):
        self.sock, self.deadline, self.maximum = sock, deadline, maximum
        self.cancelled = cancelled

    def makefile(self, mode: str) -> io.BufferedReader:
        if mode != "rb":
            raise InvalidInputError("Unexpected HTTP socket mode")
        return io.BufferedReader(
            _DeadlineRaw(self.sock, self.deadline, self.maximum, self.cancelled)
        )


def _body(pin: OwnerPin, method: str, path: str, data: dict[str, Any] | None) -> bytes:
    if method == "GET" and path in ("/api/tags", "/api/ps", "/api/version") and data is None:
        return b""
    if method != "POST" or path != "/api/chat" or type(data) is not dict:
        raise ProbeDeferred("owner_transport_operation_denied")
    target = next((m for m in pin.models if m.model == data.get("model")), None)
    if (
        target is None
        or type(data.get("messages")) is not list
        or data["messages"]
        or data.get("stream") is not False
    ):
        raise ProbeDeferred("owner_transport_content_denied")
    if (
        type(data.get("keep_alive")) is int
        and data["keep_alive"] == 0
        and set(data) == {"model", "messages", "stream", "keep_alive"}
    ):
        return json.dumps(data, separators=(",", ":")).encode("ascii")
    options = data.get("options")
    if (
        set(data) != {"model", "messages", "stream", "keep_alive", "options"}
        or data.get("keep_alive") != "60s"
        or type(options) is not dict
        or any(type(value) is not int for value in options.values())
        or options != _profile_options(pin.runner, target.generation)
    ):
        raise ProbeDeferred("owner_transport_profile_denied")
    return json.dumps(data, separators=(",", ":")).encode("ascii")


class WindowsOwnerTransport:
    """OwnerTransport implementation; the trusted manager supplies current pins."""

    def __init__(self, current_pin: Callable[[LocalOllamaRunner], OwnerPin | None]):
        self.current_pin = current_pin

    def request(
        self,
        runner: LocalOllamaRunner,
        owner: str,
        method: str,
        path: str,
        *,
        data: dict[str, Any] | None,
        deadline: float,
        maximum: int,
    ) -> dict[str, Any]:
        if sys.platform != "win32":
            raise ProbeDeferred("owner_transport_unsupported")
        if (
            not math.isfinite(deadline)
            or type(maximum) is not int
            or not 1 <= maximum <= 256 * 1024
            or deadline - time.monotonic() > 300
        ):
            raise ProbeDeferred("owner_transport_bounds")
        pin = self.current_pin(runner)
        if pin is None or pin.runner != runner or pin.identity != owner:
            raise ProbeDeferred("owner_pin_unverified")
        payload = _body(pin, method, path, data)
        return self._exchange(pin, method, path, payload, deadline, maximum)

    def _exchange(
        self,
        pin: OwnerPin,
        method: str,
        path: str,
        payload: bytes,
        deadline: float,
        maximum: int,
        *,
        before_send: Callable[[], None] | None = None,
        on_attempt: Callable[[], None] | None = None,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> dict[str, Any]:
        """Internal socket exchange; generation caller must consume an active lease."""
        runner = pin.runner
        if (
            sys.platform != "win32"
            or not math.isfinite(deadline)
            or not 1 <= maximum <= 32 * 1024 * 1024
            or deadline - time.monotonic() > 3600
            or len(payload) > 16 * 1024 * 1024
        ):
            raise ProbeDeferred("owner_transport_bounds")
        if self.current_pin(runner) != pin or cancelled():
            raise ProbeDeferred("owner_pin_unverified_or_cancelled")
        try:
            with _process(pin.pid) as (birth, image, alive):
                if (
                    birth != pin.creation_ticks
                    or pin.binary.resolve(strict=True) != pin.binary
                    or image != pin.binary
                    or _digest(image) != pin.binary_sha256
                ):
                    raise ProbeDeferred("owner_process_pin_mismatch")
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                    sock.settimeout(min(2, _remaining(deadline)))
                    sock.bind(("127.0.0.1", 0))
                    sock.connect(("127.0.0.1", runner.port))
                    client, server = sock.getsockname(), sock.getpeername()
                    if (
                        client[0] != "127.0.0.1"
                        or server != ("127.0.0.1", runner.port)
                        or _server_pid(_tcp_table(), client, server) != pin.pid
                        or not alive()
                        or self.current_pin(runner) != pin
                    ):
                        raise ProbeDeferred("owner_connected_socket_unverified")
                    # The existing socket is kept throughout. No HTTP client is
                    # allowed to reconnect to a replacement listener.
                    header = f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{runner.port}\r\nConnection: close\r\nAccept: application/json\r\n".encode(
                        "ascii"
                    )
                    if method == "POST":
                        header += f"Content-Type: application/json\r\nContent-Length: {len(payload)}\r\n".encode(
                            "ascii"
                        )
                    if before_send is not None:
                        before_send()
                        # The lease check may have taken time; recheck the same
                        # established socket and incumbent before any user bytes.
                        if (
                            _server_pid(_tcp_table(), client, server) != pin.pid
                            or not alive()
                            or self.current_pin(runner) != pin
                        ):
                            raise ProbeDeferred("owner_connected_socket_unverified")
                    if cancelled():
                        raise ProbeDeferred("owner_transport_cancelled")
                    sock.settimeout(_remaining(deadline))
                    if on_attempt is not None:
                        on_attempt()
                    sock.sendall(header + b"\r\n" + payload)
                    response = http.client.HTTPResponse(
                        cast(
                            socket.socket,
                            _DeadlineSocket(sock, deadline, maximum + _HEADER_OVERHEAD, cancelled),
                        ),
                        method=method,
                    )
                    try:
                        response.begin()
                        lengths = response.headers.get_all("Content-Length", [])
                        encodings = response.headers.get_all("Transfer-Encoding", [])
                        if (
                            len(lengths) > 1
                            or len(encodings) > 1
                            or (lengths and encodings)
                            or (encodings and encodings[0].lower() != "chunked")
                        ):
                            raise ProbeDeferred("owner_transport_response_invalid")
                        if (
                            response.status != 200
                            or response.getheader("Content-Encoding", "identity") != "identity"
                            or (response.length is not None and response.length > maximum)
                        ):
                            raise ProbeDeferred("owner_transport_response_invalid")
                        raw = response.read(maximum + 1)
                        if (
                            response.length not in (None, 0)
                            or len(raw) > maximum
                            or not alive()
                            or self.current_pin(runner) != pin
                            or cancelled()
                        ):
                            raise ProbeDeferred("owner_transport_response_unverified")
                        _remaining(deadline)
                        result = parse_json(raw)
                        if not isinstance(result, dict):
                            raise ProbeDeferred("owner_transport_response_invalid")
                        return result
                    finally:
                        response.close()
        except (OSError, http.client.HTTPException, ValueError) as error:
            raise ProbeDeferred("owner_transport_unconfirmed") from error
