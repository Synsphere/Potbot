"""Exact, offline typed-field selection profile; never grants or executes tools."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash

PROFILE = "typed-domain-vocabulary-exact-tool-resolution-v3"
UNKNOWN = "UNKNOWN"
_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}\Z")
SYSTEM = (
    "Map the immediate request to exactly one named field from the supplied trusted domain vocabulary. "
    "A field must match the requested value exactly; never choose a related field just because it is listed. "
    "If no field has that meaning, return UNKNOWN. "
    "Keep distinctions such as original versus replacement, current versus historic, and actual versus estimated. "
    "Generic record wording is not a field. This does not select or execute a tool. "
    "Return only the JSON object with requested_field, copying a listed field name exactly or UNKNOWN."
)


def _bounded_text(value: object, limit: int) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and value == value.strip()
        and len(value.encode()) <= limit
        and not any(ord(char) < 32 for char in value)
    )


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate response key")
        result[key] = value
    return result


@dataclass(frozen=True, slots=True)
class TypedToolCandidate:
    id: str
    domain: str
    field: str
    available: bool
    approved: bool
    read_only: bool

    def __post_init__(self) -> None:
        if (
            not isinstance(self.id, str)
            or not _ID.fullmatch(self.id)
            or self.id.casefold() in {"none", "unknown"}
            or not _bounded_text(self.domain, 256)
            or not _bounded_text(self.field, 256)
            or self.field.casefold() == UNKNOWN.casefold()
            or any(
                type(flag) is not bool for flag in (self.available, self.approved, self.read_only)
            )
        ):
            raise InvalidInputError("Invalid trusted typed tool candidate")

    @property
    def eligible(self) -> bool:
        return self.available and self.approved and self.read_only


def _snapshot(registry: Sequence[TypedToolCandidate]) -> tuple[TypedToolCandidate, ...]:
    rows = tuple(registry)
    if len(rows) > 64 or any(type(row) is not TypedToolCandidate for row in rows):
        raise InvalidInputError("Invalid typed tool registry")
    if len({row.id.casefold() for row in rows}) != len(rows):
        raise InvalidInputError("Duplicate typed tool ID")
    return rows


@dataclass(frozen=True, slots=True)
class TypedDomainToolChoice:
    """An authoritative independent field ontology plus an execution registry.

    Only the domain and field vocabulary go to the model, never tool IDs,
    approval, availability, or descriptions. Caller must obtain both snapshots
    from trusted sources and still recheck the gateway's authorization.
    """

    request: str
    domain: str
    vocabulary: tuple[str, ...]
    registry: tuple[TypedToolCandidate, ...]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.request, str)
            or not self.request.strip()
            or len(self.request.encode()) > 8192
            or not _bounded_text(self.domain, 256)
            or isinstance(self.vocabulary, str)
        ):
            raise InvalidInputError("Invalid typed field selection request")
        vocabulary = tuple(self.vocabulary)
        if (
            len(vocabulary) > 64
            or any(not _bounded_text(field, 256) for field in vocabulary)
            or any(field.casefold() == UNKNOWN.casefold() for field in vocabulary)
            or len({field.casefold() for field in vocabulary}) != len(vocabulary)
        ):
            raise InvalidInputError("Invalid independent field vocabulary")
        object.__setattr__(self, "vocabulary", vocabulary)
        object.__setattr__(self, "registry", _snapshot(self.registry))

    @property
    def schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "requested_field": {
                    "type": "string",
                    "enum": [*self.vocabulary, UNKNOWN],
                }
            },
            "required": ["requested_field"],
            "additionalProperties": False,
        }

    @property
    def user(self) -> str:
        return canonical_json(
            {
                "request": self.request,
                "domain": self.domain,
                "field_vocabulary": self.vocabulary,
            }
        )

    @property
    def digest(self) -> str:
        return content_hash(
            {
                "profile": PROFILE,
                "system": SYSTEM,
                "user": self.user,
                "schema": self.schema,
                "trusted_snapshot": [asdict(row) for row in self.registry],
            }
        )

    def parse_field(self, raw: str, finish_reason: str) -> str:
        if finish_reason != "stop" or not isinstance(raw, str) or len(raw.encode()) > 4096:
            raise InvalidInputError("Incomplete typed field proposal")
        try:
            value = json.loads(raw, object_pairs_hook=_unique)
        except (ValueError, RecursionError) as exc:
            raise InvalidInputError("Invalid typed field proposal JSON") from exc
        if (
            not isinstance(value, dict)
            or set(value) != {"requested_field"}
            or not isinstance(value["requested_field"], str)
            or value["requested_field"] not in (*self.vocabulary, UNKNOWN)
        ):
            raise InvalidInputError("Invalid typed field proposal")
        return value["requested_field"]

    def resolve_field(self, field: str) -> str | None:
        if field == UNKNOWN:
            return None
        if field not in self.vocabulary:
            raise InvalidInputError("Field was not in trusted vocabulary")
        matches = [
            row.id
            for row in self.registry
            if row.eligible and row.domain == self.domain and row.field == field
        ]
        return matches[0] if len(matches) == 1 else None

    def parse(self, raw: str, finish_reason: str) -> str | None:
        return self.resolve_field(self.parse_field(raw, finish_reason))

    def recheck(
        self,
        field: str,
        selected: str,
        current_vocabulary: Sequence[str],
        current_registry: Sequence[TypedToolCandidate],
    ) -> TypedToolCandidate:
        """Check exact field, unchanged ontology, unique eligible match and current metadata."""
        current = TypedDomainToolChoice(
            self.request,
            self.domain,
            tuple(current_vocabulary),
            _snapshot(current_registry),
        )
        if (
            not isinstance(selected, str)
            or current.vocabulary != self.vocabulary
            or self.resolve_field(field) != selected
            or current.resolve_field(field) != selected
        ):
            raise InvalidInputError("Typed proposal no longer matches an eligible capability")
        previous = next(row for row in self.registry if row.id == selected)
        updated = next(row for row in current.registry if row.id == selected)
        if previous != updated:
            raise InvalidInputError("Typed proposal metadata changed")
        return updated
