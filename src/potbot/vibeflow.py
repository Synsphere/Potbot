"""Best-effort host-side VibeFlow results and event notifications."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from importlib import import_module
from uuid import UUID

from potbot.tools.secrets import CaptureRedactor

_LOG = logging.getLogger(__name__)
_MAX_TEXT_BYTES = 32 * 1024
_REASONING_ROLES = frozenset(
    (
        "reasoning",
        "hypothesis_generator",
        "critic",
        "investigator",
        "steering_evaluator",
        "synthesizer",
    )
)
_USAGE_NAMES = {
    "input_tokens": "input_tokens",
    "output_tokens": "output_tokens",
    "total_tokens": "total_tokens",
    "reasoning_tokens": "reasoning_tokens",
    "prompt_tokens": "input_tokens",
    "completion_tokens": "output_tokens",
}


def enabled() -> bool:
    """Whether this process may publish notifications, independent of its socket."""
    return os.environ.get("POTBOT_VIBEFLOW") != "0"


def _text_enabled() -> bool:
    return enabled() and os.environ.get("POTBOT_PONDLE_TEXT") != "0"


def start_vibeflow() -> None:
    """Start our named IPC producer and the shared tray off the startup thread.

    Call only from native/host entrypoints, not isolated model/tool workers.
    The released VibeFlow package owns singleton election and service teardown.
    """

    def start() -> None:
        try:
            moves = import_module("danceflow_vibeflow.moves")
            # VibeFlow starts its ten-second IPC deadline before importing the
            # transport. Read cold dependencies on this background thread first.
            if os.environ.get("VIBEFLOW_MOVES") != "0":
                import_module("aiohttp.web")
                import_module("socketio")
                import_module("engineio.async_drivers.aiohttp")
            service = moves.ensure_service(producer="Potbot")
            if service is None and os.environ.get("VIBEFLOW_MOVES") != "0":
                _LOG.warning("VibeFlow producer did not start")
        except Exception as error:
            _LOG.warning("VibeFlow unavailable (%s)", type(error).__name__)

    try:
        threading.Thread(target=start, name="potbot-vibeflow-start", daemon=True).start()
    except Exception as error:
        _LOG.warning("VibeFlow startup unavailable (%s)", type(error).__name__)


# The tray can show CUEs on the desktop. Only these literal labels and a
# bounded count may cross that boundary, even when content logging is on.
_NOTICES = {
    "inference.completed": "Inference complete",
    "inference.incomplete": "The model stopped before completing its response",
    "inference.failed": "Inference failed",
    "inference.cancelled": "Inference cancelled",
    "routing.qualified": "Model passed a routing benchmark",
    "routing.below_target": "Model fell short of its routing target",
    "routing.unavailable": "Routing benchmark unavailable",
    "routing.runner_limit_exceeded": "Model memory use exceeded the routing limit",
    "routing.runner_unverified": "Model memory use could not be verified",
    "routing.restart_required": "Routing settings changed. Restart required",
    "embedding.completed": "Embeddings complete",
    "reasoning.started": "Reasoning workflow started",
    "reasoning.completed": "Reasoning workflow complete",
    "reasoning.blocked": "Reasoning workflow blocked",
    "reasoning.interrupted": "Reasoning workflow interrupted",
    "reasoning.failed": "Reasoning workflow failed",
    "reasoning.steering.responded": "Reasoning guidance evaluated",
    "coding.review": "Changes are ready for review",
    "coding.question": "The coding agent needs an answer",
    "coding.paused": "Coding paused",
    "coding.stale_source": "Coding stopped because the source changed",
    "coding.exhausted": "Coding budget exhausted",
    "job.claimed": "Background job started",
    "job.succeeded": "Background job complete",
    "job.failed": "Background job failed",
    "job.cancelled": "Background job cancelled",
    "job.indeterminate": "Job outcome needs reconciliation",
    "job.heartbeat_delayed": "Job heartbeat delayed",
    "job.heartbeat_resumed": "Job heartbeat resumed",
    "model.install.start": "Model installation started",
    "model.install.completed": "Model installation complete",
    "server.ready": "API configuration loaded",
    "worker.started": "Background worker process started",
    "worker.database_wait": "Worker waiting for the database",
    "worker.database_ready": "Worker database connection restored",
    "service.restart": "Restarting a service component",
    "service.stopped": "Service stopped",
    "service.debugger_stopped": "Debugger stopped and needs recovery",
    "service.operator_stop_blocked": "Operator shutdown blocked",
    "service.worker_blocked": "Worker startup blocked",
    "service.worker_accounting_ready": "Worker accounting ready",
    "service.xpra_blocked": "Workspace display needs recovery",
}


def notify_event(kind: str, *, invocations: int | None = None) -> bool:
    """Queue an allowlisted metadata-only CUE. True means queued, never delivered."""
    try:
        summary = _NOTICES.get(kind)
        if (
            summary is None
            or not enabled()
            or os.environ.get("VIBEFLOW_CUES") == "0"
            or os.environ.get("VIBEFLOW_MOVES") == "0"
        ):
            return False
        details = {}
        if type(invocations) is int and 0 <= invocations < 2**31:
            details["invocations"] = invocations
        cues = import_module("danceflow_vibeflow.cues")
        return bool(
            cues.publish_cue(
                producer="Potbot",
                kind="potbot." + kind,
                subject=kind.partition(".")[0].title(),
                summary=summary,
                evidence="metadata",
                details=details,
            )
        )
    except Exception as error:
        _LOG.warning("VibeFlow notification unavailable (%s)", type(error).__name__)
        return False


def notify_model_residency(
    operation_id: str,
    model: str,
    device: str,
    operation: str,
    state: str,
    percent: int | None = None,
    *,
    revision: int | None = None,
) -> bool:
    """Report owner-observed placement only; never infer progress or authority.

    A coordinator supplies a fresh opaque ID per durable placement intent and
    the exact registered model tag. Ollama presently supplies no measured
    placement percentage: pass None, not an invented estimate. Start and
    terminal reports use revisions zero and one; a future measured stream
    supplies increasing explicit revisions, including its terminal report.
    """
    try:
        if (
            not enabled()
            or os.environ.get("VIBEFLOW_CUES") == "0"
            or os.environ.get("VIBEFLOW_MOVES") == "0"
            or not isinstance(operation_id, str)
            or not re.fullmatch(r"[0-9a-f]{32}", operation_id)
            or not isinstance(model, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,179}", model)
            or ".." in model
            or device not in ("cpu", "gpu")
            or operation not in ("load", "unload")
            or state not in ("started", "running", "completed", "failed", "uncertain", "cancelled")
            or (percent is not None and (type(percent) is not int or not 0 <= percent <= 100))
        ):
            return False
        if revision is None:
            if state == "running":
                return False
            revision = 0 if state == "started" else 1
        if type(revision) is not int or not 0 <= revision < 2**31:
            return False
        label = "Loading" if operation == "load" else "Unloading"
        summaries = {
            "started": f"{label} model",
            "running": f"{label} model",
            "completed": f"{label} model complete",
            "failed": f"{label} model failed",
            "uncertain": f"{label} model outcome uncertain",
            "cancelled": f"{label} model cancelled",
        }
        # Schema-1 details remain compatible with older installed VibeFlow
        # packages. The new shared tray displays these as one progress card.
        details = {
            "device": device,
            "operation": operation,
            "progress": {
                "update_id": operation_id,
                "revision": revision,
                "state": "running" if state in ("started", "running") else state,
                "value": percent,
                "maximum": 100 if percent is not None else None,
            },
        }
        cues = import_module("danceflow_vibeflow.cues")
        return bool(
            cues.publish_cue(
                producer="Potbot",
                kind="potbot.model.residency.progress",
                subject=f"{model} | {device.upper()}",
                summary=summaries[state],
                evidence="measurement" if percent is not None else "metadata",
                details=details,
            )
        )
    except Exception as error:
        _LOG.warning("VibeFlow placement notification unavailable (%s)", type(error).__name__)
        return False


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
    if (
        not enabled()
        or role not in _REASONING_ROLES
        or finish_reason != "stop"
        or os.environ.get("VIBEFLOW_PONDLES") == "0"
    ):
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
            completed_ns = (
                (elapsed.days * 86400 + elapsed.seconds) * 10**6 + elapsed.microseconds
            ) * 1000
        pondles = import_module("danceflow_vibeflow.pondles")
        return bool(
            pondles.publish_pondle(
                result_id=UUID(str(result_id)).hex,
                model=model,
                provider=provider,
                role=role,
                source=source,
                completed_ns=completed_ns if completed_ns is not None else time.time_ns(),
                text=text,
                truncated=truncated,
                usage=_reported_usage(usage),
            )
        )
    except Exception as error:
        # No raw provider exception, result or credentials in monitoring logs.
        _LOG.warning("Pondle publication unavailable (%s)", type(error).__name__)
        return False
