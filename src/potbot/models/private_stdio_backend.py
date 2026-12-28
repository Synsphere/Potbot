"""Manager-private stdio backend protocol prototype.

A reviewed runtime registration must explicitly implement this pipe protocol
without alternative network ingress. No existing Ollama build is such a
registration: changing to this backend requires independent qualification.
Production configuration cannot register arbitrary executables or arguments.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import secrets
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.routing_resources import ProbeDeferred
from potbot.models.ollama_runner import LocalOllamaRunner
from potbot.models.owner_bound_transport import ModelPin, OwnerPin, _digest, _process
from potbot.models.providers.protocols import parse_json


@dataclass(frozen=True, slots=True)
class ReviewedStdioRuntime:
    """Trusted code registration, not a configuration or user command parser."""

    runtime_id: str
    binary: Path
    binary_sha256: str
    arguments: tuple[str, ...]
    launch_sha256: str
    artifacts: tuple[tuple[Path, str], ...] = ()

    def verify(self) -> None:
        if (
            not self.runtime_id
            or self.runtime_id.lower().startswith("ollama")
            or self.binary.resolve(strict=True) != self.binary
            or _digest(self.binary) != self.binary_sha256
            or self.launch_sha256
            != content_hash([self.runtime_id, self.binary_sha256, self.arguments])
            or any(
                path.resolve(strict=True) != path or _digest(path) != pin
                for path, pin in self.artifacts
            )
        ):
            raise InvalidInputError("Unverified private stdio runtime registration")


# No existing qualified native Ollama profile can be silently substituted.
# A real reviewed stdio runtime requires a new registration AND requalification.
PRODUCTION_REGISTRATIONS: tuple[ReviewedStdioRuntime, ...] = ()


class PrivateStdioBackend:
    """One manager-owned child with private pipe handles; no raw public endpoint.

    This class is a backend transport primitive, not proof that arbitrary code
    is safe just because it was started with pipes. Only reviewed registrations
    known to have no alternate ingress can be admitted by production assembly.
    Synthetic tests supply a deliberately harmless registered fixture.
    """

    kind = "private_stdio_v1"

    def __init__(
        self,
        registration: ReviewedStdioRuntime,
        runner: LocalOllamaRunner,
        models: tuple[ModelPin, ...],
    ):
        registration.verify()
        self.registration = registration
        system = os.environ.get("SystemRoot")
        env = {"PATH": str(registration.binary.parent)}
        if system:
            env.update(
                {
                    "SystemRoot": system,
                    "WINDIR": system,
                    "PATH": os.pathsep.join(
                        (str(registration.binary.parent), str(Path(system) / "System32"))
                    ),
                }
            )
        self.process = subprocess.Popen(
            [str(registration.binary), *registration.arguments],
            cwd=registration.binary.parent,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.failed = False
        self.lock = threading.Lock()
        try:
            with _process(self.process.pid) as (birth, image, alive):
                if image != registration.binary or not alive():
                    raise ProbeDeferred("private_stdio_child_unverified")
                self.pin = OwnerPin(
                    runner,
                    self.process.pid,
                    birth,
                    image,
                    registration.binary_sha256,
                    secrets.token_hex(32),
                    registration.launch_sha256,
                    models,
                )
        except BaseException:
            self.close()  # Only our explicitly launched child process.
            raise

    def current_pin(self, runner: LocalOllamaRunner) -> OwnerPin | None:
        if self.failed or runner != self.pin.runner or self.process.poll() is not None:
            return None
        try:
            with _process(self.pin.pid) as (birth, image, alive):
                if birth != self.pin.creation_ticks or image != self.pin.binary or not alive():
                    return None
        except (OSError, ProbeDeferred, ValueError):
            return None
        return self.pin

    def exclusive(self, pin: OwnerPin) -> bool:
        if self.current_pin(pin.runner) != pin:
            return False
        try:
            self.registration.verify()
        except (OSError, InvalidInputError, ProbeDeferred, ValueError):
            return False
        return True

    def exchange(
        self,
        pin: OwnerPin,
        method: str,
        path: str,
        payload: bytes,
        *,
        deadline: float,
        maximum: int,
        cancelled: Callable[[], bool],
    ) -> dict[str, Any]:
        if (
            not self.exclusive(pin)
            or len(payload) > 16 * 1024 * 1024
            or not 1 <= maximum <= 32 * 1024 * 1024
            or not 0 < deadline - time.monotonic() <= 3600
            or cancelled()
            or not self.lock.acquire(blocking=False)
        ):
            raise ProbeDeferred("private_stdio_backend_unavailable")
        request_id = secrets.token_hex(16)
        frame = (
            json.dumps(
                {
                    "id": request_id,
                    "method": method,
                    "path": path,
                    "payload": base64.b64encode(payload).decode("ascii"),
                },
                separators=(",", ":"),
            ).encode("ascii")
            + b"\n"
        )
        replies: queue.Queue[object] = queue.Queue(maxsize=1)

        def exchange_pipe() -> None:
            try:
                if self.process.stdin is None or self.process.stdout is None:
                    raise OSError("private pipes unavailable")
                self.process.stdin.write(frame)
                self.process.stdin.flush()
                # JSON line framing includes the request id and result envelope.
                raw = self.process.stdout.readline(maximum + 1024 + 1)
                replies.put(raw)
            except BaseException as error:
                replies.put(error)

        try:
            worker = threading.Thread(target=exchange_pipe, daemon=True)
            worker.start()
            while True:
                if cancelled() or time.monotonic() >= deadline:
                    raise ProbeDeferred("private_stdio_response_uncertain")
                try:
                    answer = replies.get(timeout=min(0.1, max(0, deadline - time.monotonic())))
                    break
                except queue.Empty:
                    continue
            if (
                not isinstance(answer, bytes)
                or not answer.endswith(b"\n")
                or len(answer) > maximum + 1024
                or self.current_pin(pin.runner) != pin
            ):
                raise ProbeDeferred("private_stdio_response_unverified")
            result = parse_json(answer)
            if (
                set(result) != {"id", "result"}
                or result["id"] != request_id
                or not isinstance(result["result"], dict)
                or len(json.dumps(result["result"], ensure_ascii=False).encode("utf-8")) > maximum
            ):
                raise ProbeDeferred("private_stdio_response_unverified")
            return result["result"]
        except BaseException:
            # A pipe timeout is not proof the child stopped; fence all future
            # work until explicitly supervised teardown. Do not replay.
            self.failed = True
            raise
        finally:
            self.lock.release()

    def close(self) -> None:
        """Explicit owner teardown of the one child this object launched."""
        self.failed = True
        if self.process.poll() is None:
            self.process.terminate()
            self.process.wait(timeout=10)
        for stream in (self.process.stdin, self.process.stdout):
            if stream is not None:
                stream.close()
