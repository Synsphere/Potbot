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
from potbot.controller.ordinary_verified_projection_v5 import project_source as project_v5
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.models.native_results import strict_object

SOURCE = "potbot.home-supplied-fact-request/1"
RESULT = "potbot.home-supplied-fact-answer/1"
VERIFIED_ONLY_ADDENDUM = (
    "Return exactly one JSON object with keys status, answer, missing_field, no Markdown or prose. "
    "The controller has independently verified the supplied central fact in controller_verified_projection. "
    'Return status "answered", answer equal to its typed value, and missing_field null. '
    "Do not recalculate, infer additional facts, invent evidence or tools, or return a sentence. "
    "The controller separately verifies the central slot and renders it."
)
VERIFIED_ONLY_SUFFIX = "\n\n" + VERIFIED_ONLY_ADDENDUM
V5_ARITHMETIC = frozenset(("multiply_subtract", "multiply_add", "exact_divide", "exact_percent"))
V5_TEXT = frozenset(("lookup_field", "replace_token", "replace_digits", "lookup_record"))
V5_LOGIC = frozenset(("unique_match", "unique_order", "unique_min_eligible"))
V5_MODEL_SCOPE = "ordinary-verified-only-synthesis-v5"
EXTENDED_MODEL_SCOPE = "ordinary-verified-only-controller-extended-v1"

MAX_SOURCE_BYTES = 16384
_MAX_INTEGER = 10**9
_BASE = {"schema", "operation", "requested_field", "kind"}


@dataclass(frozen=True, slots=True)
class SuppliedFieldBinding:
    """Exact independently host-owned lexical field binding, never model supplied.

    The trusted host selects the canonical field ID and exact case-sensitive
    source label for this actor, operation, full canonical source digest and
    optional requested record. This value does not prove external facts.
    """

    actor: WorkspaceContext
    source_sha256: str
    operation: str
    field_id: str
    source_label: str
    requested_record_id: str | None = None


@dataclass(frozen=True, slots=True)
class SuppliedFactRequest:
    """Exact host-selected supplied-context record; not an external authority."""

    actor: WorkspaceContext
    source_json: str
    source_sha256: str
    field_binding: SuppliedFieldBinding | None = None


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
    return type(x) is str and re.fullmatch(r"[A-Za-z][A-Za-z0-9_ -]{0,63}", x) is not None


def _exact_value(x: Any, kind: str) -> bool:
    return _integer(x) if kind == "integer" else _string(x) if kind == "string" else False


def _validate_field_binding(request: SuppliedFactRequest, source: dict[str, Any]) -> str | None:
    """Bind explicit label correspondence before typed projection or model planning."""
    binding = request.field_binding
    operation = source.get("operation")
    if operation not in ("lookup_field", "lookup_record"):
        _require(binding is None, "Unexpected host field binding for this operation")
        return None
    data = source.get("data")
    _require(type(data) is dict, "Exact lookup source required")
    field = source.get("requested_field")
    label = data.get("requested" if operation == "lookup_field" else "requested_field")
    _require(_field(field) and type(label) is str and bool(label), "Invalid requested lookup field")
    if field == label:
        _require(binding is None, "Redundant host field alias")
        return None
    record_id = data.get("requested_id") if operation == "lookup_record" else None
    _require(type(binding) is SuppliedFieldBinding, "Explicit host field binding required")
    assert binding is not None  # narrowed by active validation above
    _require(
        type(binding.actor) is WorkspaceContext
        and binding.actor == request.actor
        and all(
            type(x) is str
            for x in (
                binding.source_sha256,
                binding.operation,
                binding.field_id,
                binding.source_label,
            )
        )
        and (binding.requested_record_id is None or type(binding.requested_record_id) is str)
        and binding.source_sha256 == request.source_sha256
        and binding.operation == operation
        and binding.field_id == field
        and binding.source_label == label
        and binding.requested_record_id == record_id,
        "Host field binding does not match exact supplied case",
    )
    # A missing requested literal can still yield controller-unknown, but
    # duplicate literal aliases or a competing canonical field cannot dispatch.
    if operation == "lookup_field":
        rows = data.get("fields")
        _require(
            type(rows) is list and all(type(row) is dict for row in rows),
            "Invalid lookup field inventory",
        )
        labels = [row.get("field") for row in rows]
        _require(
            labels.count(label) <= 1 and field not in labels,
            "Ambiguous host field alias in supplied lookup",
        )
    else:
        rows = data.get("records")
        _require(
            type(rows) is list and all(type(row) is dict for row in rows),
            "Invalid lookup record inventory",
        )
        selected = [row for row in rows if row.get("id") == record_id]
        _require(len(selected) <= 1, "Ambiguous host record alias in supplied lookup")
        if selected:
            facts = selected[0].get("facts")
            _require(
                type(facts) is dict and field not in facts,
                "Ambiguous host field alias in supplied record",
            )
    return content_hash(
        {
            "workspace_id": str(request.actor.workspace_id),
            "principal_id": str(request.actor.principal_id),
            "source_sha256": binding.source_sha256,
            "operation": binding.operation,
            "field_id": binding.field_id,
            "source_label": binding.source_label,
            "requested_record_id": binding.requested_record_id,
        }
    )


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
    elif operation in V5_ARITHMETIC | V5_TEXT:
        source_kind = "arithmetic" if operation in V5_ARITHMETIC else "text"
        _require(
            set(source) == _BASE | {"data"}
            and kind == ("integer" if source_kind == "arithmetic" else "string")
            and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", requested) is not None
            and type(source["data"]) is dict
            and source["data"].get("operation") == operation,
            "Exact V5 supplied source required",
        )
        data = source["data"]
        try:
            projection = project_v5(source_kind, data)
        except (ValueError, TypeError, UnicodeError) as exc:
            raise InvalidInputError("Invalid V5 supplied fact") from exc
        _require(
            projection["source_sha256"] == content_hash(data) and projection["rule"] == operation,
            "Independent V5 projection source differs",
        )
        if projection["state"] == "verified":
            value = projection["value"]
            _require(_exact_value(value, kind), "Independent V5 value outside admitted slot")
        else:
            _require(
                projection["state"] == "unverified" and projection["value"] is None,
                "Unexpected independent V5 state",
            )
            reason = projection["reason"]
        frame = (
            f'The supplied "{display}" is "{{value}}".'
            if kind == "string"
            else f'The supplied "{display}" is {{value}}.'
        )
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


def _derive(
    actor: WorkspaceContext, request: SuppliedFactRequest
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Independently derive the complete verified source/result before any model."""
    _require(
        type(actor) is WorkspaceContext
        and type(request) is SuppliedFactRequest
        and request.actor == actor,
        "Host-selected supplied fact identity differs",
    )
    source = strict_object(request.source_json, maximum=MAX_SOURCE_BYTES)
    _require(
        request.source_json == canonical_json(source)
        and request.source_sha256 == content_hash(source),
        "Supplied fact digest differs",
    )
    binding_sha256 = _validate_field_binding(request, source)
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
        **({"field_binding_sha256": binding_sha256} if binding_sha256 is not None else {}),
    }
    return reference, result, source


@dataclass(frozen=True, slots=True)
class SuppliedFactPlan:
    """Host-facing predispatch split; a verified payload is not model admission.

    Uncertain supplied-data results have no model context at all. The host
    must use the already settled deterministic answer. A verified payload
    still requires separate exact synthesis qualification and availability.
    """

    source_sha256: str
    controller_answer: OrdinaryFactAnswer
    model_context_json: str | None
    model_scope: str | None

    @property
    def model_candidate_allowed(self) -> bool:
        return self.model_context_json is not None

    @property
    def model_system_suffix(self) -> str | None:
        return VERIFIED_ONLY_SUFFIX if self.model_candidate_allowed else None

    @property
    def model_context(self) -> dict[str, Any] | None:
        if self.model_context_json is None:
            return None
        return strict_object(self.model_context_json, maximum=MAX_SOURCE_BYTES + 2048)


def plan_supplied_fact(actor: WorkspaceContext, request: SuppliedFactRequest) -> SuppliedFactPlan:
    """Resolve uncertainty entirely in the controller before model routing."""
    reference, result, source = _derive(actor, request)
    slot = reference["verified_slot"]
    text = verify_and_render(canonical_json(slot), "stop", reference)
    if slot["status"] == "unknown":
        return SuppliedFactPlan(
            request.source_sha256,
            OrdinaryFactAnswer(
                text, canonical_json(result), "not_admitted", "deterministic_controller_unknown"
            ),
            None,
            None,
        )
    # Only independently computed supplied data, never a sealed answer key
    # or the raw evidence payload. No explicit model qualification is implied.
    operation = source["operation"]
    if operation in V5_LOGIC:
        source_kind, model_source = "logic", source["logic"]
    elif operation in V5_ARITHMETIC | V5_TEXT:
        source_kind = "arithmetic" if operation in V5_ARITHMETIC else "text"
        model_source = source["data"]
    else:
        source_kind = "text" if operation == "lookup" else "arithmetic"
        model_source = {
            k: v for k, v in source.items() if k not in {"schema", "requested_field", "kind"}
        }
    model_context = {
        "ordinary_task_scope": "supplied task facts only; no external actions or tools",
        "central_answer_contract": {
            "requested_field": reference["requested_field"],
            "answer_type": reference["kind"],
            "schema": "ordinary-central-answer-slot-v3",
        },
        "controller_verified_source": {"kind": source_kind, "source": model_source},
        "controller_verified_projection": {
            "state": "verified",
            "value": slot["answer"],
            "source_sha256": content_hash(model_source),
            "rule": operation,
        },
    }
    return SuppliedFactPlan(
        request.source_sha256,
        OrdinaryFactAnswer(
            text, canonical_json(result), "not_supplied", "deterministic_controller"
        ),
        canonical_json(model_context),
        V5_MODEL_SCOPE
        if operation in V5_ARITHMETIC | V5_TEXT | V5_LOGIC
        and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", reference["requested_field"]) is not None
        else EXTENDED_MODEL_SCOPE,
    )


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
    _require(type(allow_controller_fallback) is bool, "Invalid controller fallback policy")
    reference, result, _ = _derive(actor, request)
    slot = reference["verified_slot"]
    if slot["status"] == "unknown":
        # There should not be a candidate for this case at all. Preserve an
        # unexpected candidate as rejected, even if it happened to say unknown.
        _require(
            candidate_raw is not None or finish_reason is None, "Unexpected candidate finish reason"
        )
        text = verify_and_render(canonical_json(slot), "stop", reference)
        return OrdinaryFactAnswer(
            text,
            canonical_json(result),
            "rejected" if candidate_raw is not None else "not_admitted",
            "deterministic_controller_unknown",
        )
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
