"""Bounded inherited pipes and shutdown for one exact owned Syn child."""

from __future__ import annotations

import os
import selectors
import subprocess
import time
from typing import Any

from potbot.domain.errors import StateMismatchError

from .contracts import document


class PrivateSynSession:
    def __init__(self, process: subprocess.Popen[bytes]):
        self.process = process
        self.buffer = bytearray()
        self.initial: dict[str, Any] | None = None

    @property
    def healthy(self) -> bool:
        return self.process.poll() is None

    def read(self, *, timeout: int = 120) -> dict[str, Any]:
        if self.process.stdout is None:
            raise StateMismatchError("Syn private session has no public response pipe")
        deadline = time.monotonic() + timeout
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            while b"\n" not in self.buffer:
                if self.process.poll() is not None:
                    raise StateMismatchError("Syn private session exited; deployment fenced")
                if time.monotonic() >= deadline:
                    raise StateMismatchError("Syn response exceeded its deadline")
                if not selector.select(0.1):
                    continue
                part = os.read(self.process.stdout.fileno(), min(4096, 65538 - len(self.buffer)))
                if not part:
                    raise StateMismatchError("Syn closed its public response pipe")
                self.buffer.extend(part)
                if len(self.buffer) > 65537:
                    raise StateMismatchError("Syn public response exceeded its bound")
        line, _, remainder = self.buffer.partition(b"\n")
        self.buffer[:] = remainder
        return document(bytes(line), canonical_only=True)

    def stop(self) -> None:
        if self.process.stdin is not None:
            try:
                self.process.stdin.close()
            except BrokenPipeError:
                pass
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            # This exact Popen child is the only process this controller owns.
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        if self.process.stdout is not None:
            self.process.stdout.close()
