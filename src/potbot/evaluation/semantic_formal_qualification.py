"""Formal semantic evidence gate. No routing grants or inference at import/CLI.

Signed provenance is verified against operator-pinned identities. Signatures
do not prove someone is human or independent: the operator must verify that.
Generated/test fixtures can exercise the gate but cannot issue quality evidence.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.advanced_semantic_probes import CALIBRATION, NARRATIVE, REPEAT, OrderCase
from potbot.evaluation.agentic_gold_authentication import _verify
from potbot.evaluation.agentic_model_bench import ModelTarget, RoutingTargets, _wilson_lower
from potbot.evaluation.agentic_qualification_policy import fields, require
from potbot.evaluation.lexical_confusion_probes import LEXICAL
from potbot.evaluation.paraphrase_probes import SCHEMA, ParaphraseCase, normalize, parse_answer
from potbot.evaluation.paraphrase_review import _diversity, _tokens, score
from potbot.evaluation.routing_probes import sample_size
from potbot.evaluation.semantic_probes import DIVERSITY, ENTAILMENT, RELATIONS, EntailmentCase

FORMAL = "potbot-semantic-formal-v1"
TRUST = "potbot.semantic-trust/1"
HOLDOUT = "potbot.semantic-holdout/1"
RECEIPT = "potbot.semantic-quality-evidence/1"
CLOSED = {ENTAILMENT, LEXICAL, CALIBRATION}
SCOPE_MODES = {
    **{s: ("entailment",) for s in CLOSED},
    NARRATIVE: ("ordering",),
    SCHEMA: ("recognition", "generation"),
    DIVERSITY: ("generation",),
    REPEAT: ("generation",),
}
MAX_ATTEMPTS = 10000


def digest(value: object) -> str:
    require(
        isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value),
        "Expected SHA-256 digest",
    )
    return value


def text(value: object, bound: int = 512) -> str:
    require(
        isinstance(value, str) and 0 < len(value.strip()) <= bound and len(value) <= bound,
        "Invalid bounded text",
    )
    return value


def integer(value: object, lower: int, upper: int) -> int:
    require(type(value) is int and lower <= value <= upper, "Invalid integer")
    return value


def utc(value: object) -> datetime:
    stamp = datetime.fromisoformat(text(value, 40))
    require(stamp.utcoffset() == UTC.utcoffset(stamp), "Timestamp must be UTC")
    return stamp


def signed_message(statement: object) -> str:
    return "Potbot formal semantic evidence v1\n" + canonical_json(statement) + "\n"


def _signed(envelope, signer, expected):
    packet = fields(envelope, {"statement", "proof"}, "signed semantic statement")
    require(
        packet["statement"] == expected, "Signed semantic statement differs from expected binding"
    )
    _verify(packet["proof"], signer["signer_sha256"], signed_message(expected), signer["id"])


def _signer(value):
    row = fields(value, {"id", "signer_sha256"}, "human signer")
    text(row["id"], 128)
    digest(row["signer_sha256"])
    return row


def _scope(raw):
    scope = fields(
        raw,
        {
            "suite",
            "mode",
            "tier",
            "unit",
            "target",
            "profile",
            "model_configuration_sha256",
            "runtime_sha256",
            "transport_sha256",
            "sampling_sha256",
            "grader_sha256",
        },
        "semantic scope",
    )
    require(
        scope["suite"] in SCOPE_MODES and scope["mode"] in SCOPE_MODES[scope["suite"]],
        "Unknown semantic suite/mode",
    )
    require(scope["tier"] in RoutingTargets().percentages(), "Unknown difficulty")
    require(
        scope["unit"] in ("clause", "story")
        if scope["suite"] in (DIVERSITY, REPEAT)
        else scope["unit"] is None,
        "Wrong workload unit",
    )
    target = ModelTarget.from_dict(scope["target"])
    require(
        target.backend != "deterministic" and "synthesis" in target.roles,
        "Expected exact measured semantic transport target",
    )
    require(
        json.loads(canonical_json(asdict(target))) == scope["target"],
        "Target must be canonical/full",
    )
    from potbot.models.model_io_adapters import TEXT_ADAPTERS, compatible

    require(
        scope["profile"] in TEXT_ADAPTERS and compatible(scope["profile"], target.model),
        "Invalid exact adapter profile",
    )
    for key in (
        "model_configuration_sha256",
        "runtime_sha256",
        "transport_sha256",
        "sampling_sha256",
        "grader_sha256",
    ):
        digest(scope[key])
    return scope, target


def _policy(raw, scope):
    p = fields(
        raw,
        {
            "minimum_class_groups",
            "maximum_class_imbalance",
            "minimum_class_accuracy_bps",
            "review_control_groups_per_class",
            "review_control_accuracy_bps",
            "diversity",
        },
        "operator criteria",
    )
    threshold = RoutingTargets().target(scope["tier"]) * 100
    integer(p["minimum_class_groups"], 10, 1000)
    integer(p["maximum_class_imbalance"], 1, 2)
    integer(p["minimum_class_accuracy_bps"], threshold, 10000)
    if scope["mode"] == "generation":
        integer(p["review_control_groups_per_class"], 10, 1000)
        integer(p["review_control_accuracy_bps"], threshold, 10000)
        if scope["suite"] in (DIVERSITY, REPEAT):
            d = fields(
                p["diversity"],
                {"attempts_per_source", "minimum_distinct", "minimum_mean_source_edit_bps"},
                "explicit diversity criteria",
            )
            require(
                d["attempts_per_source"] == 3,
                "Operator-approved diversity horizon is three attempts",
            )
            integer(d["minimum_distinct"], 2, d["attempts_per_source"])
            integer(d["minimum_mean_source_edit_bps"], 2000, 10000)
        else:
            require(p["diversity"] is None, "Single rewrite must not claim repeated diversity")
    else:
        require(
            p["diversity"] is None
            and p["review_control_groups_per_class"] is None
            and p["review_control_accuracy_bps"] is None,
            "Non-generation workload has no review policy",
        )
    return p


def _trust(raw):
    trust = fields(
        raw,
        {
            "schema",
            "evidence_kind",
            "scope",
            "criteria",
            "holdout_sha256",
            "frozen_at",
            "author",
            "gold_reviewer",
            "run_observer",
            "output_reviewers",
        },
        "semantic trust",
    )
    require(
        trust["schema"] == TRUST
        and trust["evidence_kind"] in ("human_validated_natural", "synthetic_test"),
        "Wrong semantic trust",
    )
    scope, target = _scope(trust["scope"])
    _policy(trust["criteria"], scope)
    digest(trust["holdout_sha256"])
    utc(trust["frozen_at"])
    require(
        isinstance(trust["output_reviewers"], list)
        and len(trust["output_reviewers"]) == (2 if scope["mode"] == "generation" else 0),
        "Generation needs exactly two independently pinned reviewers",
    )
    signers = [_signer(trust[k]) for k in ("author", "gold_reviewer", "run_observer")]
    signers += [_signer(v) for v in trust["output_reviewers"]]
    require(
        len({v["id"].casefold() for v in signers}) == len(signers)
        and len({v["signer_sha256"] for v in signers}) == len(signers),
        "Signer identities must be distinct",
    )
    return trust, scope, target


def _case(ref, mode):
    require(isinstance(ref, dict) and ref.get("mode") == mode, "Wrong reference mode")
    text(ref.get("case_id"), 128)
    text(ref.get("category"), 128)
    text(ref.get("source"), 2048)
    text(ref.get("prompt"), 8192)
    if mode == "entailment":
        fields(
            ref,
            {
                "case_id",
                "category",
                "source",
                "candidate",
                "relation",
                "prompt",
                "mode",
                "answer_key",
            },
            "entailment reference",
        )
        text(ref["candidate"], 2048)
        require(
            ref["relation"] in RELATIONS and ref["answer_key"] == "relation",
            "Invalid gold relation",
        )
        return EntailmentCase(**ref)
    if mode == "ordering":
        fields(
            ref,
            {"case_id", "category", "source", "labels", "edges", "prompt", "mode", "answer_key"},
            "ordering reference",
        )
        labels, edges = ref["labels"], ref["edges"]
        require(
            isinstance(labels, list)
            and 2 <= len(labels) <= 10
            and all(isinstance(x, str) and x and not any(c.isspace() for c in x) for x in labels)
            and len(set(labels)) == len(labels)
            and isinstance(edges, list)
            and all(
                isinstance(e, list) and len(e) == 2 and e[0] != e[1] and all(x in labels for x in e)
                for e in edges
            )
            and ref["answer_key"] == "order",
            "Invalid ordering constraints",
        )
        case = OrderCase(
            **{**ref, "labels": tuple(labels), "edges": tuple(tuple(e) for e in edges)}
        )
        _order_class(case)
        return case
    fields(
        ref,
        {"case_id", "category", "source", "positives", "negatives", "prompt", "mode", "choice"},
        "paraphrase reference",
    )
    require(
        isinstance(ref["positives"], list)
        and isinstance(ref["negatives"], list)
        and all(isinstance(v, str) for v in ref["positives"] + ref["negatives"])
        and (
            ref["choice"] in ("A", "B", "C", "D") if mode == "recognition" else ref["choice"] == ""
        ),
        "Invalid paraphrase gold",
    )
    return ParaphraseCase(
        **{**ref, "positives": tuple(ref["positives"]), "negatives": tuple(ref["negatives"])}
    )


def _order_class(case):
    remaining = set(case.labels)
    multiple = False
    while remaining:
        available = {
            x for x in remaining if not any(a in remaining and b == x for a, b in case.edges)
        }
        require(bool(available), "Cyclic narrative constraints")
        multiple |= len(available) > 1
        remaining.remove(min(available))
    return "multiple" if multiple else "unique"


def _label(case):
    if case.mode == "entailment":
        return case.relation
    if case.mode == "ordering":
        return _order_class(case)
    if case.mode == "recognition":
        return case.choice
    return "generation"


def validated_holdout(trust_raw, holdout_raw, author_proof, gold_proof):
    trust, scope, target = _trust(trust_raw)
    holdout = fields(
        holdout_raw,
        {
            "schema",
            "evidence_kind",
            "suite",
            "mode",
            "tier",
            "unit",
            "development",
            "cases",
            "review_controls",
        },
        "semantic holdout",
    )
    require(
        holdout["schema"] == HOLDOUT
        and holdout["evidence_kind"] == trust["evidence_kind"]
        and content_hash(holdout) == trust["holdout_sha256"]
        and all(holdout[k] == scope[k] for k in ("suite", "mode", "tier", "unit")),
        "Holdout scope/digest differs",
    )
    development = fields(
        holdout["development"],
        {"manifest_sha256", "families", "source_sha256"},
        "development exclusion ledger",
    )
    digest(development["manifest_sha256"])
    require(
        isinstance(development["families"], list)
        and isinstance(development["source_sha256"], list),
        "Invalid leakage ledger",
    )
    dev_families = {text(v, 128) for v in development["families"]}
    dev_sources = {digest(v) for v in development["source_sha256"]}
    require(
        bool(dev_families) and bool(dev_sources), "Development exclusion ledger may not be empty"
    )
    require(
        isinstance(holdout["cases"], list) and 1 <= len(holdout["cases"]) <= MAX_ATTEMPTS,
        "Bad holdout size",
    )
    cases = {}
    groups = defaultdict(list)
    families = {}
    sources = {}
    semantic_inputs = set()
    for row in holdout["cases"]:
        fields(row, {"id", "family", "source_group", "reference"}, "semantic case")
        case = _case(row["reference"], scope["mode"])
        cid = text(row["id"], 128)
        family, group = text(row["family"], 128), text(row["source_group"], 128)
        require(
            cid == case.case_id and cid not in cases and family not in dev_families,
            "Duplicate/leaked case or family",
        )
        require(
            family not in families or families[family] == group,
            "Family split into pseudo-independent groups",
        )
        families[family] = group
        source = content_hash(normalize(case.source))
        require(
            source not in dev_sources and (source not in sources or sources[source] == group),
            "Source leaks or appears in multiple independent groups",
        )
        sources[source] = group
        if scope["mode"] == "entailment":
            candidate = content_hash(normalize(case.candidate))
            require(
                candidate not in dev_sources
                and (candidate not in sources or sources[candidate] == group),
                "Entailment candidate/reversal leaks across independent groups",
            )
            sources[candidate] = group
        key = content_hash(
            [normalize(case.source), case.prompt]
        )  # repeats may share prompt in one group
        if scope["suite"] != REPEAT:
            require(key not in semantic_inputs, "Repeated exact semantic input")
        semantic_inputs.add(key)
        cases[cid] = case
        groups[group].append(cid)
    require(
        len(set(families.values())) == len(families) == len(groups),
        "Each independent group must have exactly one distinct family",
    )
    horizon = sample_size(RoutingTargets().target(scope["tier"]))
    require(
        len(groups) == horizon, "Independent group count must equal frozen qualification horizon"
    )
    controls = holdout["review_controls"]
    require(
        isinstance(controls, list) and bool(controls) == (scope["mode"] == "generation"),
        "Generation requires independent reviewer controls",
    )
    control_sources = set()
    control_families = set()
    control_ids = set()
    for row in controls:
        fields(
            row,
            {"id", "family", "source", "candidate", "relation", "fluent"},
            "calibration control",
        )
        cid, fam = text(row["id"], 128), text(row["family"], 128)
        sh = content_hash(normalize(text(row["source"], 2048)))
        text(row["candidate"], 2048)
        require(
            row["relation"] in RELATIONS
            and type(row["fluent"]) is bool
            and cid not in control_ids
            and fam not in control_families
            and fam not in families
            and fam not in dev_families
            and sh not in sources
            and sh not in dev_sources
            and sh not in control_sources,
            "Calibration family/source overlap",
        )
        control_ids.add(cid)
        control_sources.add(sh)
        control_families.add(fam)
    require(
        _class_gate(
            scope, trust["criteria"], _groups_classes(cases, groups, dict.fromkeys(cases, True))
        ),
        "Frozen holdout does not meet class balance/minimums",
    )
    if scope["mode"] == "generation":
        require(
            all(
                sum(r["relation"] == relation for r in controls)
                >= trust["criteria"]["review_control_groups_per_class"]
                for relation in RELATIONS
            ),
            "Frozen reviewer controls lack independently sampled classes",
        )
        require(
            all(
                sum(r["fluent"] is fluency for r in controls)
                >= trust["criteria"]["review_control_groups_per_class"]
                for fluency in (True, False)
            ),
            "Frozen reviewer controls lack balanced fluency examples",
        )
    if scope["suite"] in (DIVERSITY, REPEAT):
        for ids in groups.values():
            by_source = defaultdict(list)
            for cid in ids:
                by_source[cases[cid].source].append(cid)
            for cids in by_source.values():
                require(len(cids) == 3, "Frozen diversity/repeat source requires three attempts")
                prompts = {cases[c].prompt for c in cids}
                if scope["suite"] == REPEAT:
                    require(
                        len(prompts) == 1
                        and {c.rsplit("-", 1)[-1] for c in cids} == {"0", "1", "2"},
                        "Frozen repeat source needs identical prompt and three distinct trial IDs",
                    )
                else:
                    require(len(prompts) == 3, "Frozen diversity strategies must differ")
    for actor, proof in (("author", author_proof), ("gold_reviewer", gold_proof)):
        _signed(
            proof,
            trust[actor],
            {
                "kind": actor,
                "trust_sha256": content_hash(trust),
                "holdout_sha256": content_hash(holdout),
                "frozen_at": trust["frozen_at"],
                "evidence_kind": trust["evidence_kind"],
                "attests_independent_gold_and_disjoint_families": True,
                "attests_no_candidate_results_seen": True,
            },
        )
    return trust, scope, target, cases, dict(groups)


def _groups_classes(cases, groups, passed):
    counts = defaultdict(dict)
    for group, ids in groups.items():
        for label in {_label(cases[c]) for c in ids}:
            counts[label][group] = all(passed[c] for c in ids if _label(cases[c]) == label)
    return {
        label: {
            "groups": len(values),
            "passed": sum(values.values()),
            "accuracy": sum(values.values()) / len(values),
        }
        for label, values in counts.items()
    }


def _class_gate(scope, criteria, rows):
    labels = (
        set(RELATIONS)
        if scope["mode"] == "entailment"
        else {"unique", "multiple"}
        if scope["mode"] == "ordering"
        else set("ABCD")
        if scope["mode"] == "recognition"
        else {"generation"}
    )
    if set(rows) != labels:
        return False
    counts = [r["groups"] for r in rows.values()]
    return (
        min(counts) >= criteria["minimum_class_groups"]
        and max(counts) <= min(counts) * criteria["maximum_class_imbalance"]
        and all(
            r["accuracy"] >= criteria["minimum_class_accuracy_bps"] / 10000 for r in rows.values()
        )
    )


def blind_packet(holdout, cases, adapted, identity):
    """No model identity or gold labels appear on the reviewer-facing packet."""
    items = {}
    attempts = {}
    controls = {}
    for cid, case in cases.items():
        candidate = parse_answer(adapted.get(cid), "paraphrase")
        if (
            candidate is None
            or _tokens(candidate) == _tokens(case.source)
            or case.outcome(adapted.get(cid)) in ("copied", "meaning_changed")
        ):
            attempts[cid] = None
            continue
        rid = content_hash([case.source, candidate])
        items[rid] = {"review_id": rid, "source": case.source, "candidate": candidate}
        attempts[cid] = rid
    for row in holdout["review_controls"]:
        rid = content_hash([row["source"], row["candidate"]])
        require(rid not in items, "Reviewer control overlaps target generation")
        items[rid] = {"review_id": rid, "source": row["source"], "candidate": row["candidate"]}
        controls[rid] = row["relation"]
    packet = {
        "schema": "potbot-blind-paraphrase-review-v1",
        "items": [
            items[k] for k in sorted(items, key=lambda k: content_hash(["semantic-blind-v1", k]))
        ],
    }
    private = {
        "schema": "potbot-blind-paraphrase-index-v1",
        "packet_sha256": content_hash(packet),
        "fixture": identity,
        "controls": controls,
        "runs": [
            {
                "identity": identity,
                "target": None,
                "profile": None,
                "attempts": [
                    {
                        "case_id": cid,
                        "source_id": content_hash(cases[cid].source),
                        "review_id": rid,
                        "status": "review" if rid else "unscored",
                        "elapsed_ms": None,
                        "input_tokens": None,
                        "output_tokens": None,
                        "billed_microunits": None,
                    }
                    for cid, rid in attempts.items()
                ],
            }
        ],
    }
    return packet, private, attempts, items


def _review_generation(trust, holdout, cases, adapted, identity, reviews, run_time):
    packet, private, attempts, items = blind_packet(holdout, cases, adapted, identity)
    require(isinstance(reviews, list) and len(reviews) == 2, "Need two signed blind reviews")
    votes = []
    for signer, envelope in zip(trust["output_reviewers"], reviews, strict=True):
        statement = fields(
            envelope["statement"],
            {"kind", "trust_sha256", "reviewed_at", "attests_blinded_independent_review", "rating"},
            "generation review statement",
        )
        require(
            statement["kind"] == "output_reviewer"
            and statement["trust_sha256"] == content_hash(trust)
            and statement["attests_blinded_independent_review"] is True
            and utc(statement["reviewed_at"]) >= run_time,
            "Review outside frozen scope",
        )
        rating = fields(
            statement["rating"], {"reviewer_id", "packet_sha256", "ratings"}, "reviewer ratings"
        )
        require(
            rating["reviewer_id"] == signer["id"]
            and rating["packet_sha256"] == content_hash(packet),
            "Review identity or packet mismatch",
        )
        for row in rating["ratings"]:
            fields(row, {"review_id", "relation", "fluent"}, "blind rating")
        _signed(envelope, signer, statement)
        votes.append(rating)
    summary = score(packet, private, votes)
    criteria = trust["criteria"]
    calibrated = all(
        all(
            c["planned"] >= criteria["review_control_groups_per_class"]
            and c["rated"] == c["planned"]
            and c["correct"] / c["planned"] >= criteria["review_control_accuracy_bps"] / 10000
            for c in reviewer["control_classes"].values()
        )
        for reviewer in summary["reviewer_calibration"]
    )
    maps = [
        {r["review_id"]: (r["relation"], r["fluent"]) for r in vote["ratings"]} for vote in votes
    ]
    control_fluency = {
        content_hash([r["source"], r["candidate"]]): r["fluent"] for r in holdout["review_controls"]
    }
    fluency_calibration = []
    for votes in maps:
        by_class = {}
        for gold in (True, False):
            keys = [rid for rid, fluent in control_fluency.items() if fluent is gold]
            correct = sum(rid in votes and votes[rid][1] is gold for rid in keys)
            by_class[str(gold)] = {"planned": len(keys), "correct": correct}
            calibrated &= correct / len(keys) >= criteria["review_control_accuracy_bps"] / 10000
        fluency_calibration.append(by_class)
    summary["reviewer_fluency_calibration"] = fluency_calibration
    accepted = {
        cid: rid is not None and all(v.get(rid) == ("equivalent", True) for v in maps)
        for cid, rid in attempts.items()
    }
    return accepted, calibrated, summary, attempts, items


def _diversity_gate(criteria, cases, groups, accepted, attempts, items):
    policy = criteria["diversity"]
    if policy is None:
        return True, []
    diagnostics = []
    for group, ids in groups.items():
        by_source = defaultdict(list)
        for cid in ids:
            by_source[cases[cid].source].append(cid)
        for source, cids in by_source.items():
            require(len(cids) == policy["attempts_per_source"], "Wrong frozen attempts per source")
            alternatives = {normalize(items[attempts[c]]["candidate"]) for c in cids if accepted[c]}
            metrics = _diversity(source, alternatives)
            value = metrics["mean_source_token_edit_distance"]
            passes = (
                metrics["accepted_distinct_wordings"] >= policy["minimum_distinct"]
                and value is not None
                and value >= policy["minimum_mean_source_edit_bps"] / 10000
            )
            diagnostics.append(
                {"group": group, "source_sha256": content_hash(source), **metrics, "passes": passes}
            )
    return all(r["passes"] for r in diagnostics), diagnostics


def evaluate(
    trust_raw,
    holdout,
    author_proof,
    gold_proof,
    manifest,
    report,
    journal,
    observer_proof,
    reviews=(),
    *,
    now=None,
):
    """Recompute from durable terminal receipts; signers scoped to immutable evidence.

    Missing/held attempts fail the group. Malformed or replayed journals raise,
    rather than returning a partially favorable receipt. A rejected result is
    diagnostic only, never a model qualification or dispatch authorization.
    """
    from potbot.evaluation.semantic_formal_run import verified_answers

    trust, scope, target, cases, groups = validated_holdout(
        trust_raw, holdout, author_proof, gold_proof
    )
    current = datetime.now(UTC) if now is None else now
    statement = fields(
        observer_proof["statement"],
        {
            "kind",
            "trust_sha256",
            "manifest_sha256",
            "report_sha256",
            "journal_sha256",
            "completed_at",
            "attests_exact_runtime_transport_model_and_no_replay",
        },
        "run observation",
    )
    stamp = utc(statement["completed_at"])
    expected = {
        "kind": "run_observer",
        "trust_sha256": content_hash(trust),
        "manifest_sha256": content_hash(manifest),
        "report_sha256": content_hash(report),
        "journal_sha256": content_hash(journal),
        "completed_at": statement["completed_at"],
        "attests_exact_runtime_transport_model_and_no_replay": True,
    }
    require(utc(trust["frozen_at"]) <= stamp <= current, "Invalid run chronology")
    _signed(observer_proof, trust["run_observer"], expected)
    adapted = verified_answers(trust, cases, target, manifest, report, journal)
    review_summary, diversity = None, []
    calibrated = diversity_passes = True
    if scope["mode"] == "generation":
        accepted, calibrated, review_summary, attempts, items = _review_generation(
            trust, holdout, cases, adapted, manifest["plan_sha256"], reviews, stamp
        )
        for envelope in reviews:
            require(utc(envelope["statement"]["reviewed_at"]) <= current, "Future review")
        diversity_passes, diversity = _diversity_gate(
            trust["criteria"], cases, groups, accepted, attempts, items
        )
    else:
        require(not reviews, "Closed labels do not accept generation review")
        accepted = {
            cid: cid in adapted and case.outcome(adapted[cid]) == "correct"
            for cid, case in cases.items()
        }
    group_passed = sum(all(accepted[c] for c in ids) for ids in groups.values())
    lower = _wilson_lower(group_passed, len(groups))
    threshold = RoutingTargets().target(scope["tier"]) / 100
    classes = _groups_classes(cases, groups, accepted)
    class_passes = _class_gate(scope, trust["criteria"], classes)
    semantic_passes = lower >= threshold
    settled = (
        report["scored"] == len(cases) and not report["held_cases"] and report["remaining"] == 0
    )
    all_pass = semantic_passes and class_passes and calibrated and diversity_passes and settled
    details = {
        "schema": "potbot.semantic-qualification-diagnostic/1",
        "scope": scope,
        "evaluated_groups": len(groups),
        "passed_groups": group_passed,
        "attempts": len(cases),
        "accepted_attempts": sum(accepted.values()),
        "wilson_lower_95": lower,
        "threshold": threshold,
        "classes": classes,
        "complete_settled_observations": settled,
        "class_gate_passes": class_passes,
        "semantic_gate_passes": semantic_passes,
        "reviewer_calibration_passes": calibrated,
        "diversity_gate_passes": diversity_passes,
        "diversity": diversity,
        "review_summary": review_summary,
        "would_pass": all_pass,
        "quality_evidence": None,
        "production_qualified": False,
        "dispatch_granted": False,
    }
    if all_pass and trust["evidence_kind"] == "human_validated_natural":
        details["quality_evidence"] = {
            "schema": RECEIPT,
            "scope": scope,
            "trust_sha256": content_hash(trust),
            "holdout_sha256": content_hash(holdout),
            "author_proof_sha256": content_hash(author_proof),
            "gold_proof_sha256": content_hash(gold_proof),
            "observer_proof_sha256": content_hash(observer_proof),
            "review_sha256": [content_hash(v) for v in reviews],
            "groups": len(groups),
            "passed_groups": group_passed,
            "wilson_lower_95": lower,
            "dispatch_granted": False,
            "deployment_review_required": True,
        }
    return details


def _strict_json(raw):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            require(key not in value, "Duplicate JSON field in evidence")
            value[key] = item
        return value

    return json.loads(raw, object_pairs_hook=unique)


def read_run(directory):
    """Read only committed v4 artifacts; reject ambiguous JSON or torn journal."""
    root = Path(directory)
    paths = [root / name for name in ("manifest.json", "report.json", "journal.jsonl")]
    require(
        all(p.is_file() and p.stat().st_size <= 64_000_000 for p in paths),
        "Run evidence missing or exceeds bound",
    )
    manifest, report = (_strict_json(p.read_bytes()) for p in paths[:2])
    journal = paths[2].read_bytes()
    require(not journal or journal.endswith(b"\n"), "Journal has an uncommitted final record")
    return manifest, report, [_strict_json(line) for line in journal.splitlines()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--trust", type=Path, required=True, help="Operator-owned pre-registered trust file"
    )
    parser.add_argument(
        "--trust-sha256",
        required=True,
        help="Canonical trust digest pinned by operator, independently of the evidence bundle",
    )
    parser.add_argument(
        "--bundle",
        type=Path,
        required=True,
        help="Private holdout/proofs/reviews bundle, without trust or run data",
    )
    parser.add_argument(
        "--run-dir", type=Path, required=True, help="Existing durable v4 run directory"
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    require(
        args.trust.stat().st_size <= 1_000_000 and args.bundle.stat().st_size <= 64_000_000,
        "Semantic bundle too large",
    )
    trust = _strict_json(args.trust.read_bytes())
    require(content_hash(trust) == digest(args.trust_sha256), "Operator trust pin differs")
    bundle = fields(
        _strict_json(args.bundle.read_bytes()),
        {"holdout", "author_proof", "gold_proof", "observer_proof", "reviews"},
        "private evidence bundle",
    )
    manifest, report, journal = read_run(args.run_dir)
    result = evaluate(
        trust,
        bundle["holdout"],
        bundle["author_proof"],
        bundle["gold_proof"],
        manifest,
        report,
        journal,
        bundle["observer_proof"],
        bundle["reviews"],
    )
    with args.output.open("x", encoding="utf-8") as stream:
        stream.write(canonical_json(result) + "\n")


if __name__ == "__main__":
    main()
