"""Explicit valid-time bounds for an approved workflow revision."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

from potbot.domain.errors import InvalidInputError

_INSTANT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def memory_instant(value: object) -> datetime:
    """Return the instant in UTC. Preserve the original spelling in validity records."""
    if isinstance(value, str) and _INSTANT.fullmatch(value) and not value.endswith("-00:00"):
        try:
            return datetime.fromisoformat(value).astimezone(UTC)
        except (ValueError, OverflowError):
            pass
    raise InvalidInputError(
        "Workflow memory time requires an RFC 3339 timestamp with a known offset"
    )


def _bound(value: str | None) -> datetime | None:
    return None if value in (None, "open") else memory_instant(value)


@dataclass(frozen=True, slots=True)
class WorkflowValidity:
    valid_from: str | None = None
    valid_until: str | None = None

    def __post_init__(self) -> None:
        start, end = _bound(self.valid_from), _bound(self.valid_until)
        if start is not None and end is not None and start >= end:
            raise InvalidInputError("Workflow memory validity requires a nonempty interval")

    def to_dict(self) -> dict[str, str | None]:
        return {"valid_from": self.valid_from, "valid_until": self.valid_until}

    def contains(self, instant: datetime) -> Literal["applies", "outside", "unknown"]:
        start, end = _bound(self.valid_from), _bound(self.valid_until)
        if (start is not None and instant < start) or (end is not None and instant >= end):
            return "outside"
        if self.valid_from is None or self.valid_until is None:
            return "unknown"
        return "applies"
