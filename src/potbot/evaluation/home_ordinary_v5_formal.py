"""Exact ordinary verified-only V5 source manifest and model slot gate.

No model, keys, signing, release, production grant or provider authority.
Private source and independent factual references stay outside the collector.
The existing native receipt protocol observes the model, not controller-only
unknown cases. Exact central slot is graded, never natural prose.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from potbot.controller.home_ordinary_answer import (
    SOURCE,
    V5_MODEL_SCOPE,
    VERIFIED_ONLY_SUFFIX,
    SuppliedFactPlan,
    SuppliedFactRequest,
    plan_supplied_fact,
)
from potbot.controller.ordinary_v3_slot_renderer import parse_slot, verify_and_render
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_qualification_policy import fields, require
from potbot.evaluation.home_direct_qualification import (
    PLAIN_ADDENDUM,
    PROFILE_V3,
    _wire,
    direct_profile,
)
from potbot.evaluation.home_structured_state_review import DIFFICULTY, HORIZON, TARGET, _digest
from potbot.evaluation.routing_probes import difficulty
from potbot.models.prompt_compiler import compile_reasoning_prompt

PROFILE = "potbot.home-ordinary-verified-v5-native-profile/1"
MANIFEST = "potbot.home-ordinary-verified-v5-predispatch-manifest/1"
SUITE = "home-ordinary-verified-only-synthesis-v5"
REVIEW_POLICY = "exact_independently_verified_central_slot_no_prose_grade"
VALIDATION = "potbot.home-ordinary-v5-case-validation/1"
AUDIT = "potbot.home-ordinary-v5-source-adapter-audit/1"
SUFFIX_SHA = "1b4085bf0aebf48538a3a5d1e50ed80c22fb8ce463bde274b2bcccba55b13ae2"
COUNTS = {"objective_typed": HORIZON}
INPUT_PROFILE_IDENTITY = "ordinary-verified-source-v5"
CATEGORY_COUNTS = {"arithmetic": 30, "text": 36, "logic": 44}
require(
    hashlib.sha256(VERIFIED_ONLY_SUFFIX.encode()).hexdigest() == SUFFIX_SHA,
    "Ordinary verified-only suffix changed",
)

# Synthetic supplied-data cohort only. This sentinel is not provider/actor authority.
_FIXTURE_ACTOR = WorkspaceContext(UUID(int=0), UUID(int=0))


def checked_profile(raw: object) -> dict[str, Any]:
    p = fields(
        raw,
        {
            "schema",
            "base_native_profile",
            "system_suffix_sha256",
            "input_profile_identity",
            "model_scope",
        },
        "ordinary V5 native profile",
    )
    require(
        p["schema"] == PROFILE
        and p["system_suffix_sha256"] == SUFFIX_SHA
        and p["model_scope"] == V5_MODEL_SCOPE,
        "Wrong ordinary verified-only profile",
    )
    require(
        p["input_profile_identity"] == INPUT_PROFILE_IDENTITY, "Wrong V5 input profile identity"
    )
    base = direct_profile(p["base_native_profile"])
    require(base["schema"] == PROFILE_V3, "Exact native /3 token runtime required")
    return {**p, "base_native_profile": base}


def _host_plan(host: object) -> SuppliedFactPlan:
    require(
        type(host) is dict and host.get("schema") == SOURCE,
        "Exact supplied-data host source required",
    )
    body = canonical_json(host)
    result = plan_supplied_fact(
        _FIXTURE_ACTOR, SuppliedFactRequest(_FIXTURE_ACTOR, body, content_hash(host))
    )
    require(
        result.model_candidate_allowed
        and result.model_scope == V5_MODEL_SCOPE
        and result.model_context is not None
        and result.model_system_suffix == VERIFIED_ONLY_SUFFIX
        and result.controller_answer.central_record["slot"]["status"] == "answered",
        "Controller-only unknown or outside V5 scope is not a model case",
    )
    return result


class _V5Case:
    def __init__(self, task: str, context: dict[str, Any]):
        self.task, self.context = task, context

    def packet(self, model: str) -> Any:
        return compile_reasoning_prompt(
            model=model, role="synthesizer", task=self.task, context=self.context
        )


def _request(
    profile: dict[str, Any], task: str, context: dict[str, Any]
) -> tuple[dict[str, Any], Any]:
    require(
        type(task) is str
        and 0 < len(task.encode()) <= 4096
        and difficulty(task + json.dumps(context)) == DIFFICULTY,
        "Not actual standard V5 task",
    )
    request, packet = _wire(profile["base_native_profile"], _V5Case(task, context))
    require(
        request["messages"][0]["content"] == packet.system + "\n\n" + PLAIN_ADDENDUM,
        "Unexpected native base compiler",
    )
    request["messages"][0]["content"] = packet.system + VERIFIED_ONLY_SUFFIX
    require(
        request["grammar"] == "" and "response_format" not in request,
        "Unexpected schema constraint",
    )
    return request, packet


def validate_public_wire(
    profile: dict[str, Any], fact: dict[str, Any], wire: str, case: dict[str, Any]
) -> None:
    """Public collector re-derives the exact verified-only native packet."""
    require(fact["constraints"] == [] and fact["evidence"] == [], "Unexpected external input")
    ctx = fields(
        fact["context"],
        {
            "ordinary_task_scope",
            "central_answer_contract",
            "controller_verified_source",
            "controller_verified_projection",
        },
        "V5 verified-only context",
    )
    contract = fields(
        ctx["central_answer_contract"],
        {"requested_field", "answer_type", "schema"},
        "V5 central slot contract",
    )
    pair = fields(ctx["controller_verified_source"], {"kind", "source"}, "V5 typed source")
    src = pair["source"]
    require(
        type(src) is dict
        and type(src.get("operation")) is str
        and pair["kind"] in ("arithmetic", "text", "logic"),
        "Invalid V5 supplied source",
    )
    # This formal selected source scope has exact same-name lookups (no private alias
    # mapping needs exposure). The final private rederivation checks it again.
    host = {
        "schema": SOURCE,
        "operation": src["operation"],
        "requested_field": contract["requested_field"],
        "kind": contract["answer_type"],
        ("logic" if pair["kind"] == "logic" else "data"): src,
    }
    rebuilt = _host_plan(host)
    require(
        canonical_json(rebuilt.model_context) == canonical_json(ctx),
        "Public V5 projection not independently rederived",
    )
    expected, packet = _request(profile, fact["task"], ctx)
    require(
        packet.identity == case["packet_sha256"] and canonical_json(expected) == wire,
        "Exact V5 compiler/wire differs",
    )


def _text(value: object, n: int = 128) -> bool:
    return (
        type(value) is str
        and 0 < len(value) <= n
        and value == value.strip()
        and all(c.isprintable() for c in value)
    )


def prepare_manifest(
    profile: object,
    mapping_rows: Sequence[object],
    sealed_references: Sequence[object],
    validation_records: Sequence[object],
    *,
    source_revision: str,
    run_nonce: str,
    queue_sha256: str,
    sealed_key_sha256: str,
    adapter_audit: object,
    source_hashes: dict[str, str],
    publisher_cold_gpu_floor_mib: int | None = None,
    publisher_segment: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], tuple[dict[str, Any], ...]]:
    p = checked_profile(profile)
    require(
        publisher_cold_gpu_floor_mib is None
        or (type(publisher_cold_gpu_floor_mib) is int and publisher_cold_gpu_floor_mib == 4500),
        "Only explicit bounded creator cold GPU allowance is supported",
    )
    require(
        type(source_revision) is str and re.fullmatch("[a-f0-9]{40}", source_revision) is not None,
        "Invalid source revision",
    )
    for value in (run_nonce, queue_sha256, sealed_key_sha256):
        _digest(value)
    require(
        len(mapping_rows) == len(sealed_references) == len(validation_records) == HORIZON,
        "Exact independently verified 110-case model-only cohort required",
    )
    audit = fields(
        adapter_audit,
        {
            "schema",
            "queue_sha256",
            "sealed_key_sha256",
            "mapping_sha256",
            "reference_sha256",
            "adapter_source_sha256",
            "rows",
        },
        "ordinary V5 independent source audit",
    )
    require(
        audit["schema"] == AUDIT
        and audit["queue_sha256"] == queue_sha256
        and audit["sealed_key_sha256"] == sealed_key_sha256
        and audit["mapping_sha256"] == content_hash(list(mapping_rows))
        and audit["reference_sha256"] == content_hash(list(sealed_references))
        and type(audit["rows"]) is list
        and len(audit["rows"]) == HORIZON,
        "Independent source audit differs",
    )
    _digest(audit["adapter_source_sha256"])
    ids, sources, families, family_ids, source_ids, proof_ids = (
        set(),
        set(),
        set(),
        set(),
        set(),
        set(),
    )
    plan, wires = [], []
    categories = {"arithmetic": 0, "text": 0, "logic": 0}
    strata: dict[str, int] = {}
    retained_positions: set[int] = set()
    for mapped, reference, validation, audited in zip(
        mapping_rows, sealed_references, validation_records, audit["rows"], strict=True
    ):
        m = fields(
            mapped,
            {
                "id",
                "source_id",
                "source_case_sha256",
                "source_family_id",
                "source_family_sha256",
                "source_context_sha256",
                "input_profile_sha256",
                "family",
                "mechanism_stratum",
                "task",
                "context",
                "host_request",
                "host_request_sha256",
                "actual_tier_precheck",
            }
            | (
                {"retained_v4_position"}
                if type(mapped) is dict and "retained_v4_position" in mapped
                else set()
            ),
            "ordinary V5 input case",
        )
        cid, sid = m["id"], m["source_id"]
        require(
            type(cid) is str
            and re.fullmatch("[a-f0-9]{24}", cid) is not None
            and cid not in ids
            and _text(sid)
            and sid not in source_ids
            and _text(m["source_family_id"])
            and m["source_family_id"] not in family_ids,
            "Duplicate or invalid source/case identity",
        )
        source_id, family = _digest(m["source_case_sha256"]), _digest(m["source_family_sha256"])
        require(
            source_id not in sources
            and family not in families
            and family == content_hash(m["source_family_id"])
            and sid == source_id[:24],
            "Duplicate or mismatched source/family digest",
        )
        if "retained_v4_position" in m:
            position = m["retained_v4_position"]
            require(
                type(position) is int
                and 1 <= position <= HORIZON
                and position not in retained_positions,
                "Invalid retained source lineage",
            )
            retained_positions.add(position)
        ids.add(cid)
        source_ids.add(sid)
        sources.add(source_id)
        families.add(family)
        family_ids.add(m["source_family_id"])
        _digest(m["source_context_sha256"])
        case_pin = content_hash(
            {
                "source_case_sha256": source_id,
                "profile": INPUT_PROFILE_IDENTITY,
                "task": m["task"],
                "context": m["context"],
            }
        )
        require(
            m["input_profile_sha256"] == case_pin
            and cid == case_pin[:24]
            and m["host_request_sha256"] == content_hash(m["host_request"])
            and _text(m["family"])
            and _text(m["mechanism_stratum"])
            and m["actual_tier_precheck"] == DIFFICULTY,
            "Source profile or tier differs",
        )
        computed = _host_plan(m["host_request"])
        ctx = computed.model_context
        require(
            ctx is not None and canonical_json(ctx) == canonical_json(m["context"]),
            "Actual controller context differs from independent source",
        )
        slot = computed.controller_answer.central_record["slot"]
        contract, pair, projection = (
            ctx["central_answer_contract"],
            ctx["controller_verified_source"],
            ctx["controller_verified_projection"],
        )
        ref = fields(
            reference,
            {
                "id",
                "source_id",
                "source_case_sha256",
                "input_profile_sha256",
                "requested_field",
                "kind",
                "verified_slot",
                "renderer_frame",
                "mechanism_stratum",
                "source_sha256",
                "source_kind",
            },
            "V5 sealed reference",
        )
        require(
            ref["id"] == cid
            and ref["source_id"] == sid
            and ref["source_case_sha256"] == source_id
            and ref["input_profile_sha256"] == case_pin
            and ref["requested_field"] == contract["requested_field"]
            and ref["kind"] == contract["answer_type"]
            and canonical_json(ref["verified_slot"]) == canonical_json(slot)
            and ref["mechanism_stratum"] == m["mechanism_stratum"]
            and ref["source_sha256"] == projection["source_sha256"]
            and ref["source_kind"] == pair["kind"],
            "Sealed central fact differs from independent derivation",
        )
        # Fixture renderer is checked as safe representation, not a model prose grade.
        try:
            verify_and_render(canonical_json(slot), "stop", ref)
        except (ValueError, TypeError, UnicodeError) as exc:
            raise InvalidInputError("Invalid independently reviewed renderer reference") from exc
        v = fields(
            validation,
            {
                "schema",
                "draft_id",
                "source_case_sha256",
                "mapping_sha256",
                "reference_sha256",
                "method",
                "proof_sha256",
            },
            "V5 objective input validation",
        )
        require(
            v["schema"] == VALIDATION
            and v["draft_id"] == cid
            and v["source_case_sha256"] == source_id
            and v["mapping_sha256"] == content_hash(m)
            and v["reference_sha256"] == content_hash(ref)
            and v["method"] == "objective_typed",
            "Independent validation outside exact source scope",
        )
        proof = _digest(v["proof_sha256"])
        require(proof not in proof_ids, "Duplicate independent validation proof")
        proof_ids.add(proof)
        row = fields(
            audited,
            {
                "draft_id",
                "source_case_sha256",
                "source_family_sha256",
                "mapping_sha256",
                "reference_sha256",
                "raw_observations_sha256",
                "source_mapping_sha256",
                "mapping_status",
                "validation_record_sha256",
            },
            "V5 adapter audit row",
        )
        require(
            row["draft_id"] == cid
            and row["source_case_sha256"] == source_id
            and row["source_family_sha256"] == family
            and row["mapping_sha256"] == content_hash(m)
            and row["reference_sha256"] == content_hash(ref)
            and row["mapping_status"] == "resolved"
            and row["validation_record_sha256"] == content_hash(v),
            "Independent audit row differs",
        )
        _digest(row["raw_observations_sha256"])
        _digest(row["source_mapping_sha256"])
        categories[pair["kind"]] += 1
        strata[m["mechanism_stratum"]] = strata.get(m["mechanism_stratum"], 0) + 1
        req, packet = _request(p, m["task"], ctx)
        body = canonical_json(req)
        require(len(body.encode()) <= 65536, "V5 wire exceeds bound")
        wires.append({"draft_id": cid, "wire_json": body})
        plan.append(
            {
                "draft_id": cid,
                "source_case_sha256": source_id,
                "source_family_sha256": family,
                "mapping_sha256": content_hash(m),
                "reference_sha256": content_hash(ref),
                "validation_sha256": content_hash(v),
                "wire_sha256": hashlib.sha256(body.encode()).hexdigest(),
                "packet_sha256": packet.identity,
                "objective_forms_sha256": content_hash(slot),
                "prompt_version": packet.prompt_version,
            }
        )
    require(
        categories == CATEGORY_COUNTS
        and len(strata) == 55
        and set(strata.values()) == {2}
        and len(retained_positions) == 31
        and len({w["wire_json"] for w in wires}) == HORIZON,
        "Cohort category/strata or duplicate wire differs",
    )
    manifest = {
        "schema": MANIFEST,
        "suite": SUITE,
        "difficulty": DIFFICULTY,
        "split": "holdout",
        "review_policy": REVIEW_POLICY,
        "target_bps": int(TARGET * 10000),
        "horizon": HORIZON,
        "source_revision": source_revision,
        "run_nonce": run_nonce,
        **(
            {"publisher_cold_gpu_floor_mib": publisher_cold_gpu_floor_mib}
            if publisher_cold_gpu_floor_mib is not None
            else {}
        ),
        "profile": p,
        "profile_sha256": content_hash(p),
        "source_sha256": source_hashes,
        "queue_sha256": queue_sha256,
        "sealed_key_sha256": sealed_key_sha256,
        "adapter_audit_sha256": content_hash(audit),
        "mapping_sha256": content_hash(list(mapping_rows)),
        "reference_sha256": content_hash(list(sealed_references)),
        "validation_sha256": content_hash(list(validation_records)),
        "validation_counts": COUNTS,
        "source_kind_counts": categories,
        "retained_source_cases": len(retained_positions),
        "plan": plan,
    }
    if publisher_segment is not None:
        from potbot.evaluation.home_publisher_resume import segment_range

        require(
            publisher_cold_gpu_floor_mib is None, "Continuation cannot reuse bounded launch policy"
        )
        manifest["publisher_segment"] = publisher_segment
        segment_range(manifest)
    return manifest, tuple(wires)


def grade_case(mapping: dict[str, Any], raw: str, finish: str, *, frozen_slot_sha256: str) -> str:
    expected = _host_plan(mapping["host_request"]).controller_answer.central_record["slot"]
    require(content_hash(expected) == _digest(frozen_slot_sha256), "Frozen central slot differs")
    try:
        actual = parse_slot(
            raw, finish, mapping["host_request"]["requested_field"], mapping["host_request"]["kind"]
        )
    except (ValueError, TypeError, UnicodeError):
        return "reject_structure_or_state"
    if canonical_json(actual) == canonical_json(expected):
        return "objective_exact_pass"
    return "reject_central_fact"
