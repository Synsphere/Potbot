"""Explicit, bounded CPU Home specialists; not registered or automatically admitted.

Only a trusted controller may invoke these functions *after* its normal
qualification, policy and receipt admission. This module has no tool access,
network connection, router registration or authority to authenticate receipts.
It rejects unsupported input and independently validates literal model output;
the checker never repairs or replaces the learned answer.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
from dataclasses import dataclass
from importlib.resources import files
from typing import Any, Literal

from potbot.controller.reasoning_result_contracts import validate_reasoning_output
from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.domain.serialization import content_hash
from potbot.models.native_results import strict_object
from potbot.models.prompt_compiler import compile_reasoning_prompt
from potbot.models.synthesis_projection import project_verified_synthesis

Stage = Literal["hypothesis_generator", "critic"]
CHECKPOINTS = {
    "hypothesis_generator": "80a5f276f0ff904b5f4f3271db1a3ba51fc6ab24288d9ea0c2eb627bff149040",
    "critic": "cd309ddf38611a83b500960191311666aff9a4001f4f876c17fbba6012658490",
    "synthesizer": "a938407e47842f80702ad2a425fef956a45a2386d0eb7544d4e8cb98ca20a226",
}
RECEIPT_SCHEMA_SHA256 = "7b614488282d7d30162816c56b63f3950de954f76615beebbe35d767b2cf0314"
_SOURCE_SCOPE = "Only supplied findings with source digests and execution receipts count."
_RECEIPT_TASK = (
    "Catalogue {subject}, revision {revision}. Only completed external_tools findings "
    "with source_sha256 and receipt_ref, matching subject and revision, count. "
    "Ignore guesses, failures and stale or foreign records. If valid findings disagree "
    "on title/count, outcome conflicted; none means unavailable. For either use null "
    "title/count. Otherwise outcome verified with agreed values. downloaded is true "
    "only if verified and a matching finding has download_artifact. Return only JSON: "
    "outcome, title, count, downloaded (boolean), receipts (all valid matching "
    "receipt_ref strings sorted)."
)


@dataclass(frozen=True, slots=True)
class VerifiedReceiptBinding:
    """Exact independently verified ledger identity supplied by the controller.

    Construct from the controller's existing trusted receipt ledger, not a
    model, an arbitrary request field, a claim, or a projection alone.
    The digest of the literal excerpt binds it to this exact controller record.
    This type is a binding, not an authorization token.
    """

    channel: str
    receipt_ref: str
    source_ref: str
    source_sha256: str
    excerpt_sha256: str


def _load(role: str) -> dict[str, Any]:
    if role not in CHECKPOINTS:
        raise InvalidInputError("Unsupported typed Home role")
    data = (
        files("potbot.models").joinpath("typed_home_data", role + "-checkpoint.json").read_bytes()
    )
    if hashlib.sha256(data).hexdigest() != CHECKPOINTS[role]:
        raise StateMismatchError("Typed Home checkpoint identity changed")
    return strict_object(data, maximum=65536)


def _sign(n: int) -> int:
    return int(n > 0) - int(n < 0)


def _predict(features: list[int], model: dict[str, Any]) -> str:
    index = 0
    nodes = model["nodes"]
    # Only the verified packaged checkpoint reaches this interpreter.
    for _ in nodes:
        left, right, field, threshold, result = nodes[index]
        if left < 0:
            return str(model["classes"][result])
        index = left if features[field] <= threshold else right
    raise StateMismatchError("Typed Home checkpoint decision did not terminate")


def _int(value: Any, *, low: int = 0, high: int = 10000) -> bool:
    return type(value) is int and low <= value <= high


def _typed_stage(
    role: Stage,
    facts: dict[str, Any],
    context: dict[str, Any],
) -> tuple[str, tuple[str, str], list[dict[str, Any]], list[int]]:
    """Check exact supported native fixture contract, not arbitrary prompt text."""
    if (
        not isinstance(facts, dict)
        or set(facts) != {"task", "evidence", "constraints"}
        or not isinstance(facts["evidence"], list)
        or len(facts["evidence"]) != 1
        or not isinstance(context, dict)
    ):
        raise InvalidInputError("Typed Home requires a single supported evidence object")
    evidence = facts["evidence"][0]
    task = facts["task"]
    if not isinstance(task, str) or not isinstance(evidence, dict):
        raise InvalidInputError("Typed Home task/evidence is invalid")
    if set(evidence) == {"minimum_capacity", "records"}:
        kind, fields, records = "cost", ("capacity", "cost"), evidence["records"]
        limit = evidence["minimum_capacity"]
        match = re.fullmatch(
            r"Investigate which [a-z -]{1,80} plan has the lowest cost among records "
            r"with capacity of at least ([0-9]+)\. Work from the frozen observations\.",
            task,
        )
        if not _int(limit, low=1) or match is None or int(match[1]) != limit:
            raise InvalidInputError("Typed Home minimum-cost task does not match evidence")
        values = [limit]
        detail = "record ID, capacity and cost"
    elif set(evidence) == {"observations", "proposed_tallies"}:
        kind, fields, records = "count", ("amber", "azure"), evidence["proposed_tallies"]
        observations = evidence["observations"]
        if (
            not isinstance(observations, list)
            or not 1 <= len(observations) <= 64
            or any(v not in ("amber", "azure") for v in observations)
            or not re.fullmatch(
                r"Investigate which proposed [a-z -]{1,80} tally matches the frozen "
                r"observations for amber and azure\. Work from the recorded values\.",
                task,
            )
        ):
            raise InvalidInputError("Typed Home tally task does not match evidence")
        values = [observations.count("amber"), observations.count("azure")]
        detail = "record ID and both counts"
    else:
        raise InvalidInputError("Unsupported typed Home evidence shape")
    allowed_constraints = (
        [
            f"For hypotheses propose exactly one supported record, giving its {detail}. "
            "Leave assumptions and questions empty.",
            "For critiques keep a branch only if its record satisfies the task, "
            "and prune or reject contradictory branches. Give a short reason for each.",
        ],
        [
            f"For hypotheses propose exactly one supported record, giving its record ID "
            f"and both {fields[0]} and {fields[1]} values. Leave assumptions and questions empty.",
            "For critiques keep a branch only if both its record and reported values satisfy "
            "the task; prune or reject contradictory branches. Give a short reason for each.",
        ],
    )
    if facts["constraints"] not in allowed_constraints:
        raise InvalidInputError("Typed Home does not accept additional task instructions")
    if not isinstance(records, list) or len(records) != 3:
        raise InvalidInputError("Typed Home scope requires exactly three records")
    ids = set()
    for record in records:
        if (
            not isinstance(record, dict)
            or set(record) != {"id", *fields}
            or not isinstance(record["id"], str)
            or not re.fullmatch(r"R[A-Z][0-9]{2}", record["id"])
            or record["id"] in ids
            or not all(_int(record[f]) for f in fields)
        ):
            raise InvalidInputError("Unsupported typed Home record")
        ids.add(record["id"])
    if role == "hypothesis_generator":
        if context:
            raise InvalidInputError("Typed hypothesis requires empty stage context")
    elif role == "critic":
        if set(context) != {"branches", "stage_outputs"}:
            raise InvalidInputError("Typed critique context must bind prior branch outputs")
        branches = context["branches"]
        if not isinstance(branches, list) or not 1 <= len(branches) <= 3:
            raise InvalidInputError("Typed critique requires one to three branches")
        branch_ids = set()
        for b in branches:
            if (
                not isinstance(b, dict)
                or set(b) != {"node_id", "hypothesis", "assumptions", "questions"}
                or not isinstance(b["node_id"], str)
                or not re.fullmatch(r"hypothesis-[1-3]", b["node_id"])
                or b["node_id"] in branch_ids
                or b["assumptions"] != []
                or b["questions"] != []
            ):
                raise InvalidInputError("Unsupported typed critique branch")
            branch_ids.add(b["node_id"])
            _branch(b, fields, records)
        proposals = [{k: v for k, v in b.items() if k != "node_id"} for b in branches]
        if context["stage_outputs"] != [content_hash({"hypotheses": proposals})]:
            raise InvalidInputError("Typed critique branch output binding differs")
    else:
        raise InvalidInputError("Unsupported typed Home role")
    return kind, fields, records, values


def _branch(
    branch: dict[str, Any],
    fields: tuple[str, str],
    records: list[dict[str, Any]],
) -> tuple[dict[str, Any], tuple[int, int]]:
    text = branch.get("hypothesis")
    match = (
        re.fullmatch(
            rf"Record (R[A-Z][0-9]{{2}}) is supported with {fields[0]} (-?\d+) "
            rf"and {fields[1]} (-?\d+)\.",
            text,
        )
        if isinstance(text, str)
        else None
    )
    if not match:
        raise InvalidInputError("Typed critique branch statement is outside the contract")
    row = next((x for x in records if x["id"] == match[1]), None)
    a, b = int(match[2]), int(match[3])
    if row is None or not -10000 <= a <= 10000 or not -10000 <= b <= 10000:
        raise InvalidInputError("Typed critique branch record/value is outside the contract")
    return row, (a, b)


def run_typed_home_stage(role: Stage, facts: dict[str, Any], context: dict[str, Any]) -> str:
    """Return a validated literal native role result for the exact typed contract."""
    kind, fields, records, values = _typed_stage(role, facts, context)
    ck = _load(role)
    votes = {q["id"]: 0 for q in records}
    for a, b in itertools.combinations(records, 2):
        if kind == "cost":
            features = [
                0,
                _sign(a["capacity"] - values[0]),
                _sign(b["capacity"] - values[0]),
                _sign(a["cost"] - b["cost"]),
                0,
                0,
                0,
                0,
            ]
        else:
            features = [
                1,
                0,
                0,
                0,
                _sign(a["amber"] - values[0]),
                _sign(a["azure"] - values[1]),
                _sign(b["amber"] - values[0]),
                _sign(b["azure"] - values[1]),
            ]
        decision = _predict(features, ck["pair"])
        if decision == "a":
            votes[a["id"]] += 1
        elif decision == "b":
            votes[b["id"]] += 1
    winners = [q for q in records if votes[q["id"]] == len(records) - 1]
    if role == "hypothesis_generator":
        if len(winners) != 1:
            raise StateMismatchError("Typed learned hypothesis has no unique selected record")
        q = winners[0]
        output = {
            "hypotheses": [
                {
                    "hypothesis": f"Record {q['id']} is supported with {fields[0]} {q[fields[0]]} "
                    f"and {fields[1]} {q[fields[1]]}.",
                    "assumptions": [],
                    "questions": [],
                }
            ]
        }
    else:
        evaluations = []
        for branch in context["branches"]:
            row, (claimed_a, claimed_b) = _branch(branch, fields, records)
            decision = _predict(
                [
                    votes[row["id"]],
                    len(records) - 1,
                    _sign(claimed_a - row[fields[0]]),
                    _sign(claimed_b - row[fields[1]]),
                ],
                ck["branch"],
            )
            keep = decision == "keep"
            evaluations.append(
                {
                    "node_id": branch["node_id"],
                    "relevance": 4,
                    "evidence_alignment": 4 if keep else 0,
                    "falsification_risk": 0 if keep else 4,
                    "uncertainty": 0,
                    "recommendation": decision,
                    "rationale": f"Record {row['id']} is recorded with {fields[0]} {row[fields[0]]} "
                    f"and {fields[1]} {row[fields[1]]}; this branch is "
                    f"{'supported' if keep else 'not supported'} by the supplied facts.",
                    "issues": [] if keep else ["Not supported by the supplied facts."],
                    "tests": [],
                }
            )
        output = {"evaluations": evaluations}
    literal = json.dumps(output, separators=(",", ":"), ensure_ascii=False)
    validated = validate_reasoning_output(role, literal, context)
    # Independent reference check *after* actual model prediction. Reject,
    # do not substitute its chosen record or mutate the literal response.
    if kind == "cost":
        eligible = sorted(
            (q for q in records if q["capacity"] >= values[0]), key=lambda q: q["cost"]
        )
        if not eligible or (len(eligible) > 1 and eligible[0]["cost"] == eligible[1]["cost"]):
            raise InvalidInputError("Typed Home minimum-cost result is not uniquely determined")
        expected = eligible[0]
    else:
        eligible = [q for q in records if [q[f] for f in fields] == values]
        if len(eligible) != 1:
            raise InvalidInputError("Typed Home tally is not uniquely determined")
        expected = eligible[0]
    if role == "hypothesis_generator":
        if len(validated) != 1 or winners[0] != expected:
            raise StateMismatchError("Typed learned hypothesis failed independent evidence check")
    else:
        for branch in context["branches"]:
            q, observed = _branch(branch, fields, records)
            correct = q == expected and observed == tuple(q[f] for f in fields)
            if (validated[branch["node_id"]]["recommendation"] == "keep") != correct:
                raise StateMismatchError("Typed learned critique failed independent evidence check")
    return literal


def _receipt_scope(task: str, context: dict[str, Any]) -> tuple[str, int]:
    scope = (
        re.match(r"^Catalogue (CAT-[0-9]{6}), revision ([0-9]{1,2})\.", task)
        if isinstance(task, str)
        else None
    )
    if not scope or task != _RECEIPT_TASK.format(subject=scope[1], revision=int(scope[2])):
        raise InvalidInputError("Unsupported typed receipt synthesis task")
    if (
        not isinstance(context, dict)
        or set(context) != {"branches", "available_evidence_tools", "verified_scope"}
        or context["available_evidence_tools"] != []
        or context["verified_scope"] != _SOURCE_SCOPE
        or not isinstance(context["branches"], list)
        or not 1 <= len(context["branches"]) <= 7
    ):
        raise InvalidInputError("Typed receipt synthesis requires the scoped controller packet")
    seen = set()
    for b in context["branches"]:
        if (
            not isinstance(b, dict)
            or set(b) != {"node_id", "hypothesis", "investigation", "critique"}
            or not isinstance(b["node_id"], str)
            or b["node_id"] in seen
            or not isinstance(b["investigation"], list)
            or len(b["investigation"]) != 1
        ):
            raise InvalidInputError("Unsupported typed receipt branch")
        seen.add(b["node_id"])
        rec = b["investigation"][0]
        if (
            not isinstance(rec, dict)
            or set(rec) != {"channel", "status", "findings"}
            or not isinstance(rec["channel"], str)
            or rec["channel"] not in {"external_tools", "external_libraries", "internal_workflows"}
            or not isinstance(rec["status"], str)
            or rec["status"] not in {"completed", "failed", "unavailable", "indeterminate"}
            or not isinstance(rec["findings"], list)
            or len(rec["findings"]) != 1
        ):
            raise InvalidInputError("Unsupported typed receipt observation")
    return scope[1], int(scope[2])


def run_typed_home_synthesis(
    task: str,
    controller_context: dict[str, Any],
    verified_bindings: tuple[VerifiedReceiptBinding, ...],
) -> str:
    """Controller-only opt-in exact typed receipt synthesis, never auth or generic prose.

    The caller must get bindings from its independent trusted receipt ledger.
    The full projected evidence inventory must match those bindings, including
    source and literal-excerpt digest. A caller-provided binding alone is not
    evidence that a receipt is authentic.
    """
    subject, revision = _receipt_scope(task, controller_context)
    ck = _load("synthesizer")
    prompt = compile_reasoning_prompt(
        model="potbot-typed-home-receipt-synthesis-cart",
        role="synthesizer",
        task=task,
        context=project_verified_synthesis(controller_context),
    )
    payload = strict_object(prompt.user.split("\n", 1)[1], maximum=65536)
    seen = []
    rows = []
    for e in payload["evidence"]:
        binding = VerifiedReceiptBinding(
            e["channel"],
            e["receipt_ref"],
            e["source_ref"],
            e["source_sha256"],
            hashlib.sha256(e["excerpt"].encode()).hexdigest(),
        )
        seen.append(binding)
        x = strict_object(e["excerpt"], maximum=4096)
        if set(x) != {"subject", "revision", "title", "count", "download_artifact"}:
            raise InvalidInputError("Unsupported typed receipt excerpt")
        artifact = x["download_artifact"]
        if (
            not isinstance(x["subject"], str)
            or not _int(x["revision"], low=1)
            or not isinstance(x["title"], str)
            or not 1 <= len(x["title"]) <= 256
            or not _int(x["count"])
            or (
                artifact is not None
                and (
                    not isinstance(artifact, str)
                    or not re.fullmatch(r"sha256:[0-9a-f]{64}", artifact)
                )
            )
        ):
            raise InvalidInputError("Unsupported typed receipt field")
        rows.append((e, x, artifact is not None))
    if (
        not isinstance(verified_bindings, tuple)
        or any(
            type(b) is not VerifiedReceiptBinding
            or not all(
                isinstance(v, str) and v
                for v in (b.channel, b.receipt_ref, b.source_ref, b.source_sha256, b.excerpt_sha256)
            )
            or not re.fullmatch(r"[0-9a-f]{64}", b.source_sha256)
            or not re.fullmatch(r"[0-9a-f]{64}", b.excerpt_sha256)
            for b in verified_bindings
        )
        or len(set(verified_bindings)) != len(verified_bindings)
        or len(set(seen)) != len(seen)
        or len({b.receipt_ref for b in seen}) != len(seen)
        or set(seen) != set(verified_bindings)
    ):
        raise StateMismatchError(
            "Projected receipt inventory differs from verified controller bindings"
        )
    selected = []
    for e, x, download in rows:
        features = [
            int(e["channel"] == "external_tools"),
            int(e["status"] == "completed"),
            int(x["subject"] == subject),
            _sign(x["revision"] - revision),
            int(bool(e["receipt_ref"])),
            int(bool(e["source_sha256"])),
            int(download),
        ]
        if _predict(features, ck["select"]) == "include":
            selected.append((e, x, download))
    pairs = [
        _predict(
            [int(a[1]["title"] == b[1]["title"]), int(a[1]["count"] == b[1]["count"])], ck["pair"]
        )
        for a, b in itertools.combinations(selected, 2)
    ]
    decision = _predict(
        [len(selected), pairs.count("disagree"), sum(q[2] for q in selected)],
        ck["disposition"],
    )
    outcome = decision.split(":")[0]
    first = selected[0][1] if selected and outcome == "verified" else None
    output = {
        "outcome": outcome,
        "title": first["title"] if first else None,
        "count": first["count"] if first else None,
        "downloaded": decision == "verified:download",
        "receipts": sorted(q[0]["receipt_ref"] for q in selected),
    }
    literal = json.dumps(output, separators=(",", ":"), ensure_ascii=False)
    # Independent receiver-side check, after inference. Never substitute this
    # expected value for the model output or infer/authenticate new receipts.
    valid = [
        (e, x, download)
        for e, x, download in rows
        if e["channel"] == "external_tools"
        and e["status"] == "completed"
        and x["subject"] == subject
        and x["revision"] == revision
    ]
    values = {(q[1]["title"], q[1]["count"]) for q in valid}
    expected_outcome = (
        "unavailable" if not valid else "conflicted" if len(values) > 1 else "verified"
    )
    expected = {
        "outcome": expected_outcome,
        "title": valid[0][1]["title"] if expected_outcome == "verified" else None,
        "count": valid[0][1]["count"] if expected_outcome == "verified" else None,
        "downloaded": expected_outcome == "verified" and any(q[2] for q in valid),
        "receipts": sorted(q[0]["receipt_ref"] for q in valid),
    }
    if strict_object(literal, maximum=4096) != expected:
        raise StateMismatchError("Typed learned synthesis failed independent receipt check")
    return literal
