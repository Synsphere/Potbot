"""Operator-owned bounded stdio RPC to a controlled Chromium inside Xpra.

Only an operator-admitted, leased Xpra *application session* can receive a
browser command. No CDP TCP endpoint or host process/socket identifier leaks to
callers. No retries for actions with indeterminate outcomes.
"""

from __future__ import annotations

import json
import os
import select
import threading
import time
from collections.abc import Callable
from typing import Any, cast

from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError, StateMismatchError
from potbot.tools.xpra_browser_worker import (
    _reject_constant,
    _unique_object,
    browser_operation_may_mutate,
    startup_receipt,
    validate_command,
    validate_startup_receipt,
)

MAX_REQUEST = 4096
MAX_REPLY = 1_500_000
MAX_STARTUP_FRAME = 512
# Includes operator admission and guest preparation before the worker's bounded
# 120-second deadline. Allow for audited cold Chromium startup on slow hosts.
# The frontend permits 165 seconds, including bounded teardown.
MAX_STARTUP_SECONDS = 150.0


class BrowserStartupFailure(CapabilityUnavailableError):
    """Safe startup diagnostics; never a successful or replayable command."""

    def __init__(self, receipt: dict[str, Any]) -> None:
        self.receipt = receipt
        # Don't expose guest-provided values; the host only accepts the closed schema.
        super().__init__("controlled browser failed to confirm startup")


class BrowserControlChannel:
    def __init__(self, process: Any, *, startup_required: bool = True) -> None:
        if process.stdin is None or process.stdout is None:
            raise StateMismatchError("controlled browser has no private command pipes")
        self.process = process
        self._lock = threading.Lock()
        self._sequence = 0
        self._buffer = bytearray()
        self._fenced = False
        self._ready = not startup_required
        self._startup_attempted = not startup_required

    def confirm_startup(
        self, *, timeout: float, healthy: Callable[[], bool] | None = None
    ) -> dict[str, Any]:
        """Consume exactly one versioned startup frame; no RPC writes beforehand."""
        with self._lock:
            if self._startup_attempted or self._fenced:
                raise StateMismatchError("browser startup confirmation already attempted")
            self._startup_attempted = True
            deadline = time.monotonic() + min(MAX_STARTUP_SECONDS, max(0.0, timeout))
            frame = bytearray()
            code = "invalid_frame"
            try:
                while True:
                    if healthy is not None:
                        code = "supervision_lost"
                        if not healthy():
                            raise ValueError("startup supervision unavailable")
                    code = "timeout"
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("startup deadline")
                    code = "channel_closed"
                    if self.process.poll() is not None:
                        # Read a pending failure frame even if the child exited.
                        if not select.select([self.process.stdout.fileno()], [], [], 0)[0]:
                            raise EOFError("startup worker exited")
                    if not select.select(
                        [self.process.stdout.fileno()], [], [], min(0.1, remaining)
                    )[0]:
                        continue
                    chunk = os.read(
                        self.process.stdout.fileno(), MAX_STARTUP_FRAME + 1 - len(frame)
                    )
                    if not chunk:
                        raise EOFError("startup pipe closed")
                    frame.extend(chunk)
                    code = "invalid_frame"
                    if len(frame) > MAX_STARTUP_FRAME:
                        raise ValueError("startup frame exceeds limit")
                    if b"\n" not in frame:
                        continue
                    line, _, trailing = frame.partition(b"\n")
                    if trailing:
                        raise ValueError("unsolicited startup bytes")
                    receipt = validate_startup_receipt(
                        json.loads(
                            line, object_pairs_hook=_unique_object, parse_constant=_reject_constant
                        )
                    )
                    if receipt["status"] == "failed":
                        self._fenced = True
                        raise BrowserStartupFailure(receipt)
                    code = "channel_closed"
                    if self.process.poll() is not None:
                        raise EOFError("browser exited at readiness")
                    code = "supervision_lost"
                    if healthy is not None and not healthy():
                        raise ValueError("startup supervision unavailable")
                    self._ready = True
                    return receipt
            except BrowserStartupFailure:
                raise
            except Exception:
                self._fenced = True
                raise BrowserStartupFailure(startup_receipt("handshake", code=code)) from None

    def call(
        self,
        command: object,
        *,
        timeout: float = 18,
        allow_login: bool = False,
        allow_private_input: bool = False,
        allow_private_transport: bool = False,
    ) -> dict[str, Any]:
        try:
            approved = validate_command(
                command,
                allow_login=allow_login,
                allow_private_input=allow_private_input,
                allow_private_transport=allow_private_transport,
            )
        except (ValueError, TypeError) as exc:
            raise InvalidInputError("invalid controlled-browser operation") from exc
        with self._lock:
            if not self._ready or self._fenced or self.process.poll() is not None:
                raise StateMismatchError("controlled browser has exited or been fenced")
            self._sequence += 1
            seq = self._sequence
            outgoing = (
                json.dumps({"id": seq, "command": approved}, separators=(",", ":")).encode("utf-8")
                + b"\n"
            )
            if len(outgoing) > MAX_REQUEST:
                raise InvalidInputError("browser operation is too large")
            try:
                self.process.stdin.write(outgoing)
                self.process.stdin.flush()
                deadline = time.monotonic() + timeout
                while True:
                    if b"\n" in self._buffer:
                        line, _, leftover = self._buffer.partition(b"\n")
                        self._buffer = bytearray(leftover)
                        data = json.loads(line)
                        if (
                            not isinstance(data, dict)
                            or data.get("id") != seq
                            or type(data.get("ok")) is not bool
                        ):
                            raise ValueError("unexpected browser worker response")
                        if "session_fenced" in data and (
                            type(data["session_fenced"]) is not bool or data["ok"]
                        ):
                            raise ValueError("invalid browser session-fence marker")
                        if not data["ok"]:
                            if data.get("session_fenced") is True:
                                # A failed observation can leave a native CDP
                                # request unresolved even though it cannot have
                                # mutated the page. Retire the channel before
                                # another caller can write while cleanup runs.
                                self._fenced = True
                                raise StateMismatchError(
                                    "controlled browser requires operator replacement"
                                )
                            # Older rootfs workers may not report an
                            # indeterminate flag. Mutation is STILL uncertain.
                            if (
                                browser_operation_may_mutate(approved)
                                or data.get("indeterminate") is True
                            ):
                                raise TimeoutError("browser action outcome is indeterminate")
                            raise InvalidInputError("browser command was rejected or failed")
                        if not isinstance(data.get("result"), dict):
                            raise ValueError("invalid browser result")
                        return cast(dict[str, Any], data["result"])
                    remain = deadline - time.monotonic()
                    if remain <= 0 or self.process.poll() is not None:
                        raise TimeoutError("browser command outcome is indeterminate")
                    if not select.select([self.process.stdout.fileno()], [], [], remain)[0]:
                        raise TimeoutError("browser command outcome is indeterminate")
                    chunk = os.read(
                        self.process.stdout.fileno(), min(8192, MAX_REPLY - len(self._buffer))
                    )
                    if not chunk:
                        raise EOFError("browser worker response channel closed")
                    self._buffer.extend(chunk)
                    if len(self._buffer) >= MAX_REPLY:
                        raise ValueError("browser worker result exceeds bound")
            except InvalidInputError:
                # An explicit worker rejection is a definite failed action.
                raise
            except (
                BrokenPipeError,
                OSError,
                TimeoutError,
                EOFError,
                ValueError,
                json.JSONDecodeError,
            ) as exc:
                # Do not retry! The worker might have clicked/submitted before a
                # disconnect. The operator must reconcile/terminate the session.
                self._fenced = True
                raise StateMismatchError(
                    "browser outcome is indeterminate; session fenced"
                ) from exc

    def close(self) -> None:
        self._fenced = True
        for stream in (self.process.stdin, self.process.stdout):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
