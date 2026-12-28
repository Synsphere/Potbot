"""Host-only ordinary Home typed central fact validation and natural rendering.

The verified slot is independently computed from a bounded supplied-data
operation, never copied from an LLM output or a caller-provided answer key.
This proves only the requested result within the supplied context, not that
the context itself is externally true. No tool or model invocation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from potbot.controller.bounded_logic_projection import project_verified_logic
from potbot.controller.ordinary_v3_slot_renderer import parse_slot, verify_and_render
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.models.native_results import strict_object

SOURCE = "potbot.home-supplied-fact-request/1"
RESULT = "potbot.home-supplied-fact-answer/1"
MAX_SOURCE_BYTES = 16384
_MAX_INTEGER = 10**9
_BASE = {"schema", "operation", "requested_field", "kind"}


@dataclass(frozen=True, slots=True)
class SuppliedFactRequest:
    """Exact host-selected supplied-context record; not an external authority."""

    actor: WorkspaceContext
    source_json: str
    source_sha256: str


@dataclass(frozen=True, slots=True)
class OrdinaryFactAnswer:
    """The internal verified facts and optional independently rendered answer.

    A rejected model candidate stays rejected even if the host explicitly
    requests the separately labelled deterministic controller fallback.
    """

    text: str | None
    central_record_json: str
    candidate_status: str
    answer_origin: str
    model_invocations: int = 0
    model_quality_verified: bool = False

    @property
    def central_record(self) -> dict[str, Any]:
        return strict_object(self.central_record_json, maximum=4096)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise InvalidInputError(message)


def _integer(x: Any) -> bool:
    return type(x) is int and -_MAX_INTEGER <= x <= _MAX_INTEGER


def _string(x: Any) -> bool:
    return type(x) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 -]{0,95}", x) is not None


def _field(x: Any) -> bool:
    return type(x) is str and re.fullmatch(r"[A-Za-z][A-Za-z0-9_ -]{0,47}", x) is not None


def _exact_value(x: Any, kind: str) -> bool:
    return _integer(x) if kind == "integer" else _string(x) if kind == "string" else False


def _reference(source: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Derive exact central answer and renderer from an admitted typed operation."""
    _require(
        _BASE <= set(source)
        and source.get("schema") == SOURCE
        and _field(source.get("requested_field"))
        and source.get("kind") in ("integer", "string"),
        "Unsupported supplied-context request",
    )
    kind, requested, operation = source["kind"], source["requested_field"], source["operation"]
    _require(type(operation) is str, "Unsupported supplied-context operation")
    display = requested.replace("_", " ")
    reason = "unique_supplied_data_result"
    value: int | str | None = None
    if operation == "lookup":
        _require(set(source) == _BASE | {"fields"}, "Exact supplied field map required")
        values = source["fields"]
        _require(
            type(values) is dict
            and len(values) <= 64
            and all(
                _field(k) and (v is None or _integer(v) or _string(v)) for k, v in values.items()
            ),
            "Unsupported supplied field data",
        )
        value = values.get(requested)
        _require(
            value is None or _exact_value(value, kind), "Requested supplied field type differs"
        )
        if value is None:
            reason = "requested_field_missing"
        frame = (
            f'The supplied "{display}" is "{{value}}".'
            if kind == "string"
            else f'The supplied "{display}" is {{value}}.'
        )
    elif operation in ("integer_sum", "integer_difference"):
        _require(
            set(source) == _BASE | {"operands"} and kind == "integer",
            "Exact integer operation required",
        )
        operands = source["operands"]
        _require(
            type(operands) is list
            and 1 <= len(operands) <= 64
            and all(_integer(x) for x in operands)
            and (operation == "integer_sum" or len(operands) == 2),
            "Invalid supplied integer operands",
        )
        value = sum(operands) if operation == "integer_sum" else operands[0] - operands[1]
        _require(_integer(value), "Supplied result exceeds the admitted integer bound")
        frame = (
            "The total is {value}." if operation == "integer_sum" else "The difference is {value}."
        )
    elif operation == "count_matches":
        _require(
            set(source) == _BASE | {"items", "match"} and kind == "integer",
            "Exact supplied counting operation required",
        )
        items, match = source["items"], source["match"]
        _require(
            type(items) is list
            and len(items) <= 64
            and _string(match)
            and all(_string(x) for x in items),
            "Invalid supplied counting data",
        )
        value = sum(x == match for x in items)
        frame = "The number of matches is {value}."
    elif operation in ("unique_match", "unique_order", "unique_min_eligible"):
        _require(
            set(source) == _BASE | {"logic"}
            and kind == "string"
            and type(source["logic"]) is dict
            and source["logic"].get("operation") == operation,
            "Exact independently evaluated logic source required",
        )
        try:
            projection = project_verified_logic(source["logic"])
        except (ValueError, TypeError, UnicodeError) as exc:
            raise InvalidInputError("Invalid bounded supplied-data logic") from exc
        _require(
            projection["source_sha256"] == content_hash(source["logic"])
            and projection["rule"] == operation,
            "Independent logic projection source differs",
        )
        if projection["state"] == "verified":
            value = projection["value"]
            _require(_string(value), "Independent logic value outside admitted slot")
        else:
            _require(
                projection["state"] == "unverified" and projection["value"] is None,
                "Unexpected independent logic state",
            )
            reason = projection["reason"]
        frame = {
            "unique_match": 'The matching record is "{value}".',
            "unique_order": 'The record at the requested rank is "{value}".',
            "unique_min_eligible": 'The lowest cost eligible record is "{value}".',
        }[operation]
    else:
        raise InvalidInputError("Unsupported supplied-context operation")
    slot = {
        "status": "answered" if value is not None else "unknown",
        "answer": value,
        "missing_field": None if value is not None else requested,
    }
    if value is None:
        frame = f'The requested "{display}" could not be determined from the supplied information.'
    # Independently computed reference must itself pass the exact typed parser.
    reference = {
        "requested_field": requested,
        "kind": kind,
        "verified_slot": slot,
        "renderer_frame": frame,
    }
    try:
        parse_slot(canonical_json(slot), "stop", requested, kind)
    except (ValueError, UnicodeError, TypeError) as exc:
        raise InvalidInputError("Supplied fact is outside the admitted slot contract") from exc
    return reference, reason


def answer_supplied_fact(
    actor: WorkspaceContext,
    request: SuppliedFactRequest,
    *,
    candidate_raw: str | None = None,
    finish_reason: str | None = None,
    allow_controller_fallback: bool = False,
) -> OrdinaryFactAnswer:
    """Verify typed central answer, then render from trusted supplied-data facts.

    Input to the independent evaluator is a host-constructed typed source,
    not a model-generated projection. A model candidate is optional and must
    match the derived slot literally; a novel prose pattern is never graded.
    An explicitly enabled controller fallback renders its own independently
    verified value, while preserving candidate failure and provenance.
    """
    _require(
        type(actor) is WorkspaceContext
        and type(request) is SuppliedFactRequest
        and request.actor == actor
        and type(allow_controller_fallback) is bool,
        "Host-selected supplied fact identity differs",
    )
    source = strict_object(request.source_json, maximum=MAX_SOURCE_BYTES)
    _require(
        request.source_json == canonical_json(source)
        and request.source_sha256 == content_hash(source),
        "Supplied fact digest differs",
    )
    reference, reason = _reference(source)
    slot = reference["verified_slot"]
    result = {
        "schema": RESULT,
        "scope": "supplied_context_only",
        "source_sha256": request.source_sha256,
        "operation": source["operation"],
        "requested_field": reference["requested_field"],
        "kind": reference["kind"],
        "slot": slot,
        "derivation_status": reason,
        "external_truth_verified": False,
    }
    if candidate_raw is None:
        _require(finish_reason is None, "Unexpected candidate finish reason")
        text = verify_and_render(canonical_json(slot), "stop", reference)
        return OrdinaryFactAnswer(
            text, canonical_json(result), "not_supplied", "deterministic_controller"
        )
    try:
        text = verify_and_render(candidate_raw, finish_reason, reference)
        return OrdinaryFactAnswer(
            text, canonical_json(result), "matched", "verified_model_slot_controller_render"
        )
    except (ValueError, TypeError, UnicodeError):
        if not allow_controller_fallback:
            return OrdinaryFactAnswer(None, canonical_json(result), "rejected", "held")
        # This is a separate independent controller result, not a repair or
        # retroactively credited candidate. Never expose malformed model text.
        text = verify_and_render(canonical_json(slot), "stop", reference)
        return OrdinaryFactAnswer(
            text, canonical_json(result), "rejected", "deterministic_controller_fallback"
        )
