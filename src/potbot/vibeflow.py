"""Best-effort host-side VibeFlow Pondles; never an execution/authority channel."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from importlib import import_module
from uuid import UUID

from potbot.tools.secrets import CaptureRedactor

_LOG = logging.getLogger(__name__)
_MAX_TEXT_BYTES = 32 * 1024
_REASONING_ROLES = frozenset(("reasoning", "hypothesis_generator", "critic", "investigator",
                              "steering_evaluator", "synthesizer"))
_USAGE_NAMES = {
    "input_tokens": "input_tokens",
    "output_tokens": "output_tokens",
    "total_tokens": "total_tokens",
    "reasoning_tokens": "reasoning_tokens",
    "prompt_tokens": "input_tokens",
    "completion_tokens": "output_tokens",
}


def enabled() -> bool:
    return os.environ.get("POTBOT_VIBEFLOW") != "0" and os.environ.get("VIBEFLOW_MOVES") != "0"


def _text_enabled() -> bool:
    return enabled() and os.environ.get("POTBOT_PONDLE_TEXT") != "0"


def start_vibeflow() -> None:
    """Start our named IPC producer and the shared tray off the startup thread.

    Call only from native/host entrypoints, not isolated model/tool workers.
    The released VibeFlow package owns singleton election and service teardown.
    """
    if not enabled():
        return

    def start() -> None:
        try:
            moves = import_module("danceflow_vibeflow.moves")
            moves.ensure_service(producer="Potbot")
        except Exception as error:
            _LOG.warning("VibeFlow unavailable (%s)", type(error).__name__)

    try:
        threading.Thread(target=start, name="potbot-vibeflow-start", daemon=True).start()
    except Exception as error:
        _LOG.warning("VibeFlow startup unavailable (%s)", type(error).__name__)


class PondleCapture:
    """Keep only a bounded prefix of already-redacted hosted output."""

    def __init__(self, capture: bool) -> None:
        self.capture = capture and _text_enabled()
        self.data = bytearray()
        self.truncated = False

    def append(self, text: str) -> None:
        if not self.capture or self.truncated:
            return
        try:
            # Bound allocation even for a provider emitting one enormous delta.
            remaining = _MAX_TEXT_BYTES - len(self.data)
            raw = text[: remaining + 1].encode("utf-8")
            self.truncated = len(raw) > remaining or len(text) > remaining + 1
            self.data.extend(raw[:remaining])
        except Exception:
            # Monitoring must not turn a valid generation into a failure.
            self.capture = False
            self.data.clear()
            self.truncated = False

    def result(self) -> tuple[str | None, bool]:
        if not self.capture:
            return None, False
        return self.data.decode("utf-8", errors="ignore"), self.truncated


def _reported_usage(usage: Mapping[str, object] | None) -> dict[str, int] | None:
    if usage is None:
        return None
    clean = {}
    for key, name in _USAGE_NAMES.items():
        value = usage.get(key)
        if type(value) is int and 0 <= value < 2**53 and name not in clean:
            clean[name] = value
    return clean or None


def publish_result(
    *,
    result_id: UUID | str,
    provider: str,
    model: str,
    role: str,
    source: str,
    finish_reason: str,
    text: str | None,
    usage: Mapping[str, object] | None = None,
    truncated: bool = False,
    completed_ns: int | None = None,
    redactor: CaptureRedactor | None = None,
    completed_at: datetime | None = None,
) -> bool:
    """Publish one normal terminal response, not failures or private thought traces.

    This function is outside Potbot's durable authority/accounting contracts.
    A missing dependency, stopped tray or full queue must not change an answer.
    """
    if (not enabled() or role not in _REASONING_ROLES or finish_reason != "stop"
            or os.environ.get("VIBEFLOW_PONDLES") == "0"):
        return False
    try:
        if not _text_enabled() or text is None:
            text, truncated = None, False
        else:
            if redactor is not None:
                # Redact known secrets before clipping; this is not a guarantee
                # against all confidential information in generated answers.
                text = redactor.redact_bytes(text.encode("utf-8")).decode("utf-8")
            capture = PondleCapture(True)
            capture.append(text)
            text, clipped = capture.result()
            truncated = (truncated or clipped) if text is not None else False
        if completed_ns is None and completed_at is not None:
            if completed_at.tzinfo is None:
                completed_at = completed_at.replace(tzinfo=UTC)
            elapsed = completed_at - datetime(1970, 1, 1, tzinfo=UTC)
            completed_ns = ((elapsed.days * 86400 + elapsed.seconds) * 10**6
                            + elapsed.microseconds) * 1000
        pondles = import_module("danceflow_vibeflow.pondles")
        return bool(pondles.publish_pondle(
            result_id=UUID(str(result_id)).hex,
            model=model,
            provider=provider,
            role=role,
            source=source,
            completed_ns=completed_ns if completed_ns is not None else time.time_ns(),
            text=text,
            truncated=truncated,
            usage=_reported_usage(usage),
        ))
    except Exception as error:
        # No raw provider exception, result or credentials in monitoring logs.
        _LOG.warning("Pondle publication unavailable (%s)", type(error).__name__)
        return False
