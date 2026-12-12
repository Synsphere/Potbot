"""Controller-owned evidence for disposable edits and bounded status reads."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from threading import Event
from typing import Any
from uuid import UUID

from potbot.domain.coding_actions import replace_text
from potbot.domain.errors import (
    OperationCancelledError,
    OperationTimeoutError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.domain.serialization import content_hash


def can_resume_edit(state: dict[str, Any], job: dict[str, Any]) -> bool:
    """Only a terminal, uncancelled verification can be reconciled by Resume."""
    edit = state.get("edit")
    if (
        job["state"] != "indeterminate"
        or job.get("cancellation_requested") is not False
        or not edit
        or state.get("stage") not in {"dispatch", "settled"}
    ):
        return False
    if job.get("error_code") not in {"timeout", "lease_expired", "internal_error"} or (
        "reports" not in edit and job.get("error_code") == "internal_error"
    ):
        return False
    pending = state.get("pending")
    if state["stage"] == "dispatch":
        return bool(
            not edit.get("retried")
            and pending
            and pending["kind"] == "verify"
            and pending["patch"] == edit["patch"]
            and pending["key"] == edit["key"]
            and pending["checks"] == edit["checks"]
        )
    return pending is None and ("reports" in edit or not edit.get("retried"))


def reconcile_edit(
    files: dict[str, str], state: dict[str, Any], checks: list[str], history: list[dict[str, Any]]
) -> tuple[dict[str, str], str]:
    """Rebuild from the previous immutable candidate, never from a partially edited tree."""
    edit = state["edit"]
    if (
        edit["before"] != content_hash([state["changes"], state["diff"]])
        or edit["checks"] != checks
        or not history
    ):
        raise StateMismatchError("Candidate base or checks changed")
    event = history[-1]
    op = event.get("operation", {})
    if (
        op.get("key") != edit["key"]
        or op.get("kind") != "verify"
        or event["stage"] not in {"dispatch", "settled"}
        or event.get("intent") != content_hash(edit)
    ):
        raise StateMismatchError("Missing matching verification receipt")
    changes, diff = replace_text(files, state["changes"], edit["args"])
    if content_hash(diff) != edit["patch"]:
        raise StateMismatchError("Recovered patch differs from the proposed edit")
    return changes, diff


def passed_all(reports: list[dict[str, Any]], checks: list[str]) -> bool:
    return bool(
        checks
        and [r["check"] for r in reports] == checks
        and all(
            r["passed"] is True and type(r.get("exit")) is int and r.get("exit") == 0
            for r in reports
        )
    )


@dataclass(frozen=True)
class WatchOwner:
    workspace: UUID
    principal: UUID
    run: UUID
    job: UUID


@dataclass(frozen=True)
class Status:
    owner: WatchOwner
    kind: str
    identity: str
    state: str


# Readers are installed by the controller, never by a model or repository.
StatusReader = Callable[[WatchOwner, float], tuple[Status, ...]]
STATES = {
    "process": {
        "queued",
        "running",
        "succeeded",
        "failed",
        "cancelled",
        "indeterminate",
        "cancelling",
    },
    "service": {"starting", "active", "ready", "stopped", "failed"},
    "ci": {"queued", "running", "succeeded", "failed", "cancelled", "skipped"},
}


def watch(
    owner: WatchOwner,
    read: StatusReader,
    guard: Callable[[], None],
    abort: Event,
    previous: list[dict[str, str]] | None,
    *,
    timeout: float = 4.0,
) -> dict[str, Any]:
    """Read only owner-bound handles. Repeated identical polls never invoke a model."""
    deadline = time.monotonic() + timeout
    while True:
        guard()
        if abort.is_set():
            raise OperationCancelledError("Status watch cancelled")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"outcome": "timeout", "statuses": previous or []}
        try:
            rows = read(owner, remaining)
        except (TimeoutError, OperationTimeoutError):
            guard()
            if abort.is_set():
                raise OperationCancelledError("Status watch cancelled") from None
            return {"outcome": "timeout", "statuses": previous or []}
        guard()
        if abort.is_set():
            raise OperationCancelledError("Status watch cancelled")
        if not 1 <= len(rows) <= 8 or any(
            item.owner != owner
            or item.state not in STATES.get(item.kind, set())
            or not item.identity
            or len(item.identity) > 256
            for item in rows
        ):
            raise ScopeDeniedError("Unavailable or foreign watch target")
        current = sorted(
            [
                {"kind": item.kind, "id": content_hash(item.identity), "state": item.state}
                for item in rows
            ],
            key=lambda x: (x["kind"], x["id"]),
        )
        keys = [(x["kind"], x["id"]) for x in current]
        if len(set(keys)) != len(keys) or (
            previous and keys != [(x["kind"], x["id"]) for x in previous]
        ):
            raise StateMismatchError("Watch target changed")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"outcome": "timeout", "statuses": previous or []}
        if not previous:
            previous = current
        if current != previous or all(
            x["state"] not in {"queued", "running", "cancelling", "starting"} for x in current
        ):
            return {
                "outcome": "changed" if current != previous else "terminal",
                "statuses": current,
            }
        abort.wait(min(0.25, remaining))


@dataclass(frozen=True)
class OwnedChecks:
    """Controller-side handles only. No model-supplied URLs, commands or process IDs.

    Process readers are bound to an existing child handle. Service readers supply
    unit, invocation and active state. The GitHub broker supplies one run response.
    Each reader must honour the remaining deadline and recheck its grant.
    """

    owner: WatchOwner
    process: tuple[str, Callable[[float], int | None]] | None = None
    service: tuple[str, str, Callable[[float], dict[str, str]]] | None = None
    ci: tuple[str, int, int, str, Callable[[float], dict[str, Any]]] | None = None

    def __call__(self, owner: WatchOwner, remaining: float) -> tuple[Status, ...]:
        if owner != self.owner:
            raise ScopeDeniedError("Status handles belong to another attempt")
        deadline = time.monotonic() + remaining

        def budget() -> float:
            left = deadline - time.monotonic()
            if left <= 0:
                raise OperationTimeoutError("Watch deadline reached")
            return left

        rows = []
        if self.process:
            identity, poll = self.process
            code = poll(budget())
            if code is not None and type(code) is not int:
                raise StateMismatchError("Invalid process result")
            rows.append(
                Status(
                    owner,
                    "process",
                    identity,
                    "running" if code is None else "succeeded" if code == 0 else "failed",
                )
            )
        if self.service:
            unit, invocation, inspect = self.service
            info = inspect(budget())
            if (
                not unit
                or not invocation
                or info.get("Id") != unit
                or info.get("InvocationID") != invocation
            ):
                raise StateMismatchError("Service instance changed")
            state = {
                "active": "active",
                "activating": "starting",
                "inactive": "stopped",
                "failed": "failed",
            }.get(info.get("ActiveState", ""))
            if state is None:
                raise StateMismatchError("Unknown service state")
            rows.append(Status(owner, "service", content_hash([unit, invocation]), state))
        if self.ci:
            repository, run, attempt, revision, fetch = self.ci
            record = fetch(budget())
            if (
                not repository
                or not re.fullmatch(r"[a-f0-9]{40}", revision)
                or type(run) is not int
                or run <= 0
                or type(attempt) is not int
                or attempt <= 0
                or not isinstance(record.get("repository"), dict)
                or record["repository"].get("full_name") != repository
                or type(record.get("id")) is not int
                or type(record.get("run_attempt")) is not int
                or record.get("id") != run
                or record.get("run_attempt") != attempt
                or record.get("head_sha") != revision
            ):
                raise StateMismatchError("CI target changed")
            phase = record.get("status")
            outcome = record.get("conclusion")
            ci_state = None
            if phase == "completed" and isinstance(outcome, str):
                ci_state = {
                    "success": "succeeded",
                    "failure": "failed",
                    "cancelled": "cancelled",
                    "skipped": "skipped",
                    "timed_out": "failed",
                    "action_required": "failed",
                    "startup_failure": "failed",
                    "stale": "failed",
                }.get(outcome)
            elif outcome is None and isinstance(phase, str):
                ci_state = {
                    "queued": "queued",
                    "waiting": "queued",
                    "pending": "queued",
                    "requested": "queued",
                    "in_progress": "running",
                }.get(phase)
            if ci_state is None:
                raise StateMismatchError("Incomplete CI result")
            rows.append(
                Status(owner, "ci", content_hash([repository, run, attempt, revision]), ci_state)
            )
        return tuple(rows)
