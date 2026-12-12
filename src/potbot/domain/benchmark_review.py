"""Bounded, read-only Home synthesis comparison evidence."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, UUID, uuid5

REVIEW_LIMIT = 20


@dataclass(frozen=True)
class BenchmarkReview:
    request_id: str
    requested_at: str
    anchor_run_id: str
    policy_id: str
    policy_epoch: int
    model: str | None
    schedule_sha256: str
    trigger: str
    decision_count: int
    status: str
    run_id: str | None = None
    report_sha256: str | None = None
    slot: int | None = None
    claims: int | None = None
    reserved_paid_call_ceiling: int | None = None
    reserved_cost_ceiling_microunits: int | None = None

    def __post_init__(self) -> None:
        for identity in (self.request_id, self.anchor_run_id, self.policy_id):
            if (
                not isinstance(identity, str)
                or str(UUID(identity)) != identity
                or not UUID(identity).int
            ):
                raise ValueError
        if (
            not isinstance(self.requested_at, str)
            or len(self.requested_at) > 48
            or "T" not in self.requested_at
            or datetime.fromisoformat(self.requested_at).utcoffset() is None
        ):
            raise ValueError
        datetime.fromisoformat(self.requested_at).astimezone(UTC)
        if self.model is not None and not re.fullmatch(r"[\w./:-]{1,200}", self.model, re.ASCII):
            raise ValueError
        if type(self.policy_epoch) is not int or not 1 <= self.policy_epoch < 2**63:
            raise ValueError
        if type(self.decision_count) is not int or (self.trigger, self.decision_count) not in {
            ("independent_regression", 1),
            ("distinct_failures", 2),
        }:
            raise ValueError
        if not re.fullmatch("[a-f0-9]{64}", self.schedule_sha256):
            raise ValueError
        counters = (
            self.slot,
            self.claims,
            self.reserved_paid_call_ceiling,
            self.reserved_cost_ceiling_microunits,
        )
        if self.status in {"pending", "running", "failed", "unavailable"}:
            if any(value is not None for value in (*counters, self.run_id, self.report_sha256)):
                raise ValueError
            return
        if self.status not in {"held", "completed", "missed"} or any(
            type(value) is not int or not 0 <= value < 2**63 for value in counters
        ):
            raise ValueError
        if self.status == "missed":
            if self.run_id is not None or self.report_sha256 is not None:
                raise ValueError
            return
        expected = uuid5(
            NAMESPACE_URL, f"potbot.benchmark-repeat/{self.schedule_sha256}/{self.slot}"
        )
        if self.run_id != str(expected) or not self.claims:
            raise ValueError
        if self.status == "completed" or self.report_sha256 is not None:
            if not self.report_sha256 or not re.fullmatch("[a-f0-9]{64}", self.report_sha256):
                raise ValueError
