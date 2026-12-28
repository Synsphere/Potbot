"""Opt-in, offline semantic development audit; never a qualification grader.

The v1 suites and their exact outcomes remain authoritative for historical
reports. Draft references below are proposals for human adjudication, not gold.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import asdict, dataclass

from potbot.evaluation.advanced_semantic_probes import OrderCase, calibration_cases, narrative_cases
from potbot.evaluation.lexical_confusion_probes import lexical_cases
from potbot.evaluation.paraphrase_probes import (
    TIERS,
    ParaphraseCase,
    cases,
    normalize,
    parse_answer,
)
from potbot.evaluation.semantic_probes import RELATIONS, EntailmentCase, entailment_cases

RUBRIC = "potbot-semantic-dev-rubric-v2-draft"
AUDIT_SCHEMA = "potbot-semantic-dev-audit/1"
QUALIFICATION_ELIGIBLE = False
TRAINING_ELIGIBLE = False
PROMPT = (
    "Compare propositions A and B in the stated context, same situation and reference "
    "time. Shared definite references denote the same entities. Treat any explicitly "
    "stated quantity, modality, order and attribution as constraints; do not assume "
    "missing facts or confuse permission with capability or possibility. "
    "equivalent: A and B both imply each other; forward_only: A implies B but not "
    "vice versa; reverse_only: B implies A but not vice versa; contradiction: A and "
    "B cannot both be true; neither: they are compatible but neither implies the "
    "other. If ambiguity prevents a unique relation, use uncertain. "
    'Return only a JSON object with exactly one string field "relation".'
)


@dataclass(frozen=True, slots=True)
class DraftCase:
    case_id: str
    legacy_ids: tuple[str, ...]
    category: str
    context: str
    source: str
    candidate: str
    provisional_relation: str
    rationale: str

    @property
    def prompt(self) -> str:
        return f"{PROMPT}\nContext: {self.context}\nA: {self.source}\nB: {self.candidate}"


# Deliberately related to existing public development families, so never new
# independent holdout units. Every provisional label requires human assessment.
DRAFT_CASES = (
    DraftCase(
        "semdev-v2-permission-01",
        ("standard-02-gen", "standard-05-gen"),
        "modality",
        "The rule describes permission and obligation, not physical ability.",
        "The steward is permitted to inspect the clock, but is not required to.",
        "The steward has permission to inspect the clock and has no obligation to do so.",
        "equivalent",
        "Both expressly describe permission and absence of obligation.",
    ),
    DraftCase(
        "semdev-v2-permission-02",
        ("standard-02-gen", "standard-05-gen"),
        "modality",
        "Capability and permission are independent properties in this context.",
        "The steward is permitted to inspect the clock.",
        "The steward is physically capable of inspecting the clock.",
        "neither",
        "Authorization neither guarantees ability nor follows from ability.",
    ),
    DraftCase(
        "semdev-v2-crates-01",
        ("complex-02-gen", "complex-05-gen"),
        "quantity",
        "There is one relevant collection of crates and one blue crate.",
        "Of exactly three crates, Dara inspected all but the blue crate.",
        "Dara inspected all crates except the blue crate.",
        "forward_only",
        "The candidate drops the exact total; all other scope is unchanged.",
    ),
    DraftCase(
        "semdev-v2-crates-02",
        ("complex-02-gen", "complex-05-gen"),
        "quantity",
        "There is one relevant collection of crates and one blue crate.",
        "Of exactly two crates, Fern inspected all but the blue crate.",
        "Fern inspected exactly one non-blue crate in the two-crate collection, not the blue crate.",
        "equivalent",
        "The two-crate total and the unique blue exception are explicit.",
    ),
    DraftCase(
        "semdev-v2-surgery-01",
        ("lex-standard-1-0", "lex-standard-1-1"),
        "directional_verb",
        "The damaged leg is a patient's attached biological limb, not a prosthesis.",
        "The surgeon amputated the patient's damaged leg.",
        "The surgeon surgically removed the patient's damaged leg from the body.",
        "equivalent",
        "In this stipulated surgical context the phrases describe the same removal.",
    ),
    DraftCase(
        "semdev-v2-surgery-02",
        ("lex-standard-1-0", "lex-standard-1-1"),
        "directional_verb",
        "The damaged leg is a patient's attached biological limb, not a prosthesis.",
        "The surgeon amputated the patient's damaged leg.",
        "The surgeon performed surgery on the patient's damaged leg.",
        "forward_only",
        "Amputation is surgery; surgery need not remove the limb.",
    ),
    DraftCase(
        "semdev-v2-lock-01",
        ("nli-complex-5-equivalent",),
        "binary_state",
        "Each of the two doors has a working lock, and each lock is in exactly one of two states: locked or unlocked.",
        "Neither of the two doors was locked.",
        "Both of the two doors were unlocked.",
        "equivalent",
        "The context excludes missing, broken and intermediate lock states.",
    ),
    DraftCase(
        "semdev-v2-lending-01",
        ("simple-01-gen", "simple-04-gen"),
        "role_direction",
        "A loan transfers use temporarily, not ownership; receipt alone does not specify ownership.",
        "Gwen lent Basil the kettle.",
        "Basil received the kettle from Gwen.",
        "forward_only",
        "Lending entails receipt but receipt alone is compatible with a gift.",
    ),
    DraftCase(
        "semdev-v2-search-01",
        ("simple-02-gen", "simple-05-gen"),
        "negation",
        "Both statements describe the same deliberate search for the same object.",
        "Basil did not find the kettle.",
        "Basil failed to locate the kettle.",
        "equivalent",
        "Under an explicit search context the pragmatic attempt ambiguity is removed.",
    ),
    DraftCase(
        "semdev-v2-report-01",
        ("complex-01-gen", "complex-04-gen"),
        "attribution",
        "To misplace an item means to lose track of where it was placed; other kinds of loss are possible.",
        "Dara reported that Hugo might have lost the kettle.",
        "Dara reported that Hugo might have misplaced the kettle.",
        "reverse_only",
        "The candidate narrows the content of the same attributed possibility.",
    ),
    DraftCase(
        "semdev-v2-condition-01",
        ("complex-00-gen", "complex-03-gen"),
        "conditional",
        "Return is a necessary condition, not a sufficient one; opening may occur later.",
        "Hugo will open the cabinet only if Evan returns the lantern.",
        "Evan must return the lantern for Hugo to open the cabinet.",
        "equivalent",
        "Both state the same necessary condition without asserting sufficiency.",
    ),
)

# Exact, bounded reference proposals. They do not rewrite the legacy positive
# bank, infer arbitrary equivalence, or constitute human-approved truth.
# These are development variants of exposed fixtures, not holdout data.
DRAFT_VARIANTS: dict[str, tuple[str, ...]] = {
    "simple-01-gen": ("Hugo was lent the violin by Evan.",),
    "simple-04-gen": ("Basil was lent the kettle by Gwen.",),
    "simple-10-gen": ("Fern was lent the radio by Basil.",),
    "simple-02-gen": ("Basil didn't find the kettle.", "Basil did not locate the kettle."),
    "simple-05-gen": ("Dara didn't find the radio.", "Dara did not locate the radio."),
    "simple-08-gen": ("Ada didn't find the bicycle.", "Ada did not locate the bicycle."),
    "standard-00-gen": ("Basil requires at least six batteries.",),
    "standard-03-gen": ("Basil requires at least two batteries.",),
    "standard-01-gen": ("Before Dara tested it, Hugo cleaned the bicycle.",),
    "standard-04-gen": ("Before Cora tested it, Hugo cleaned the clock.",),
    "complex-00-gen": ("Basil must return the compass for Gwen to open the cabinet.",),
    "complex-03-gen": ("Evan must return the lantern for Hugo to open the cabinet.",),
    "complex-02-gen": (
        "Dara inspected all 3 crates except the blue one.",
        "All 3 crates, except the blue one, were inspected by Dara.",
    ),
    "complex-05-gen": (
        "Fern inspected all 2 crates except the blue one.",
        "All 2 crates, except the blue one, were inspected by Fern.",
    ),
}


@dataclass(frozen=True, slots=True)
class ReviewEntry:
    legacy_ids: tuple[str, ...]
    risk: str
    evidence: str
    proposed_action: str
    human_review_status: str = "pending"
    legacy_gold_ambiguous: bool = False


REVIEW_REGISTER = (
    ReviewEntry(
        ("standard-02-gen", "standard-05-gen"),
        "modal ambiguity",
        "may vs can/might; permission vs ability/possibility; inspect vs look/check",
        "Adjudicate both directions; use explicit permission/capability contexts in draft.",
    ),
    ReviewEntry(
        ("simple-02-gen", "simple-05-gen"),
        "pragmatic presupposition",
        "Blind assistants disagreed on failed to locate: equivalent versus reverse_only.",
        "Do not auto-accept failed to locate; specify same deliberate search and seek human sign-off.",
    ),
    ReviewEntry(
        ("lex-standard-1-0", "lex-standard-1-1"),
        "potential gold ambiguity",
        "amputated vs removed the damaged leg in ordinary surgical context",
        "Retain old directional gold; separately review explicit biological-limb draft.",
        legacy_gold_ambiguous=True,
    ),
    ReviewEntry(
        ("nli-complex-5-equivalent",),
        "unstated binary-state assumption",
        "neither locked vs both unlocked; calibration prompt already stipulates binary states",
        "Keep old case; human-review explicit working-lock/binary-state draft.",
        legacy_gold_ambiguous=True,
    ),
    ReviewEntry(
        ("complex-02-gen", "complex-05-gen"),
        "genuine quantity loss",
        "Every crate except blue drops exact total 2/3; count-preserving active voice is different.",
        "Maintain non-equivalence of count omission; review only count-preserving variants.",
    ),
    ReviewEntry(
        ("simple-01-gen", "simple-04-gen"),
        "genuine role/action broadening",
        "Received/gave does not guarantee lending; passive recipient keeps loan relation.",
        "Review exact passive variants separately, never infer gifting equals lending.",
    ),
    ReviewEntry(
        ("complex-01-gen", "complex-04-gen"),
        "attribution and verb scope",
        "Misplaced narrows lost; independent report conjunction adds a commitment; as reported by disputed.",
        "Adjudicate scope and attribution separately; keep disputed outputs unresolved.",
    ),
    ReviewEntry(
        ("complex-00-gen", "complex-03-gen"),
        "condition vs chronology",
        "must return for opening preserves necessity; solely when may narrow timing",
        "Adjudicate conditional rewrites; avoid changing necessity into sufficiency or simultaneity.",
    ),
    ReviewEntry(
        ("standard-00-gen", "standard-01-gen", "standard-04-gen"),
        "reference coverage gap",
        "Number spelling and fronted before clauses are natural equivalent proposals.",
        "Review exact variants without broad normalization of all numeric or temporal wording.",
    ),
)


def _legacy_cases() -> dict[str, ParaphraseCase | EntailmentCase | OrderCase]:
    factories = (cases, entailment_cases, lexical_cases, calibration_cases, narrative_cases)
    result: dict[str, ParaphraseCase | EntailmentCase | OrderCase] = {}
    for factory in factories:
        for tier in TIERS:
            for split in ("screen", "extended"):
                for item in factory(tier, split):
                    if item.case_id in result:
                        raise ValueError(f"Duplicate legacy ID: {item.case_id}")
                    result[item.case_id] = item
    return result


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def _variant_review_id(case_id: str, candidate: str) -> str:
    return "semdev-v2-variant-" + _digest([case_id, candidate])[:24]


def _stamp() -> dict[str, object]:
    return {
        "rubric": RUBRIC,
        "qualification_eligible": QUALIFICATION_ELIGIBLE,
        "training_eligible": TRAINING_ELIGIBLE,
        "human_validated": False,
        "human_review_required": True,
    }


def manifest() -> dict[str, object]:
    legacy = _legacy_cases()
    ids = {case.case_id for case in DRAFT_CASES}
    if len(ids) != len(DRAFT_CASES) or ids & legacy.keys():
        raise ValueError("Draft case IDs must be unique and disjoint from legacy IDs")
    for case in DRAFT_CASES:
        if case.provisional_relation not in RELATIONS or not set(case.legacy_ids) <= legacy.keys():
            raise ValueError(f"Invalid draft case: {case.case_id}")
    for entry in REVIEW_REGISTER:
        if not set(entry.legacy_ids) <= legacy.keys():
            raise ValueError("Unknown legacy case in review register")
    for case_id, variants in DRAFT_VARIANTS.items():
        legacy_case = legacy[case_id]
        if legacy_case.mode != "generation" or any(
            legacy_case.outcome(json.dumps({"paraphrase": v})) != "needs_review" for v in variants
        ):
            raise ValueError(f"Proposed variants must be previously unreviewed: {case_id}")
    payload: dict[str, object] = {
        **_stamp(),
        "schema": "potbot-semantic-dev-manifest/1",
        "scope": "Exposed development families only; no new independent holdout units.",
        "draft_cases": [
            {**asdict(c), "prompt": c.prompt, "human_review_status": "pending"} for c in DRAFT_CASES
        ],
        "draft_variants": [
            {
                "legacy_id": cid,
                "source": legacy[cid].source,
                "proposals": [
                    {"case_id": _variant_review_id(cid, value), "candidate": value}
                    for value in values
                ],
                "human_review_status": "pending",
            }
            for cid, values in sorted(DRAFT_VARIANTS.items())
        ],
        "review_register": [asdict(entry) for entry in REVIEW_REGISTER],
        "rewrite_prompt_template": REWRITE_PROMPT,
        "rewrite_category_contexts": CATEGORY_CONTEXT,
    }
    return {**payload, "manifest_sha256": _digest(payload)}


def audit_reply(case_id: str, reply: str | None) -> dict[str, object]:
    """Report the untouched old outcome alongside a non-promotional audit status."""
    base = {
        "schema": AUDIT_SCHEMA,
        **_stamp(),
        "case_id": case_id,
        "reply_sha256": _digest(reply),
        "manifest_sha256": manifest()["manifest_sha256"],
    }
    for draft in DRAFT_CASES:
        if draft.case_id == case_id:
            label = parse_answer(reply, "relation")
            if label not in (*RELATIONS, "uncertain"):
                status = "invalid_format"
            elif label == "uncertain":
                status = "uncertain_needs_human_review"
            elif label == draft.provisional_relation:
                status = "draft_reference_match_needs_human_review"
            else:
                status = "draft_reference_mismatch_needs_human_review"
            return {
                **base,
                "legacy_outcome": None,
                "advisory_status": status,
                "provisional_relation": draft.provisional_relation,
            }
    legacy = _legacy_cases()
    if case_id not in legacy:
        raise ValueError(f"Unknown semantic case ID: {case_id}")
    case = legacy[case_id]
    outcome = case.outcome(reply)
    status = f"legacy_{outcome}"
    if outcome == "needs_review":
        status = (
            "novel_needs_human_review"
            if case.mode == "generation"
            else "uncertain_needs_human_review"
        )
        if case_id in DRAFT_VARIANTS:
            value = parse_answer(reply, "paraphrase")
            if value is not None and normalize(value) in {
                normalize(v) for v in DRAFT_VARIANTS[case_id]
            }:
                status = "draft_variant_match_needs_human_review"
    if outcome == "meaning_changed" and any(
        e.legacy_gold_ambiguous and case_id in e.legacy_ids for e in REVIEW_REGISTER
    ):
        status = "legacy_mismatch_flagged_for_human_review"
    return {**base, "legacy_outcome": outcome, "advisory_status": status}


# Prompt wording is deliberately revisioned separately from the old suite.
# Do not send this through the legacy runner under an old effective config.
REWRITE_PROMPT = (
    "Rewrite A using different words or grammatical structure without changing its meaning. "
    "Preserve the same participants and roles, exact quantities and bounds (digits or "
    "number words may be used), scope, negation, reported speaker, modality and event "
    "order. Do not make the action broader or narrower or add facts. "
    'Return only a JSON object with exactly one string field "paraphrase"; no explanation.'
)
CATEGORY_CONTEXT = {
    "modality": "Here may means permission, not capability or mere possibility; preserve lack of obligation.",
    "quantity": "Retain the exact numeric lower bound; do not replace at least with exactly or at most.",
    "negation": "Both statements concern the same deliberate search for the same object.",
    "scope_exception": "Preserve the exact total number as well as the unique excluded blue crate.",
    "conditional": "Only if is a necessary condition, not a sufficient condition or a claim of simultaneity.",
    "attribution": "Preserve the attribution and possibility; do not make an independent assertion or narrow lost to misplaced.",
    "role_direction": "Lending is temporary use rather than gifting; preserve lender, recipient and item.",
    "event_order": "Keep the exact earlier/later events and respective actors.",
    "lexical": "Keep the action and its scope; a related action is not necessarily equivalent.",
}


def generation_prompt(legacy_id: str) -> dict[str, object]:
    case = _legacy_cases().get(legacy_id)
    if not isinstance(case, ParaphraseCase) or case.mode != "generation":
        raise ValueError("The prompt command requires a public legacy generation ID")
    context = CATEGORY_CONTEXT[case.category]
    prompt = f"{REWRITE_PROMPT}\nContext: {context}\nA: {case.source}"
    return {
        **_stamp(),
        "schema": "potbot-semantic-dev-prompt/1",
        "case_id": f"semdev-v2-rewrite-{legacy_id}",
        "derived_from_legacy_id": legacy_id,
        "prompt": prompt,
        "prompt_sha256": _digest(prompt),
        "manifest_sha256": manifest()["manifest_sha256"],
        "scope": "Draft development prompt; exposed source family; not an independent holdout.",
    }


def blind_review_packet() -> dict[str, object]:
    """Draft relation packet without provisional answers or author rationale."""
    items = [
        {
            "case_id": case.case_id,
            "context": case.context,
            "source": case.source,
            "candidate": case.candidate,
            "prompt": case.prompt,
        }
        for case in DRAFT_CASES
    ]
    legacy = _legacy_cases()
    context = "Original wording; no additional facts are stipulated."
    for cid, variants in DRAFT_VARIANTS.items():
        source = legacy[cid].source
        for candidate in variants:
            items.append(
                {
                    "case_id": _variant_review_id(cid, candidate),
                    "context": context,
                    "source": source,
                    "candidate": candidate,
                    "prompt": f"{PROMPT}\nContext: {context}\nA: {source}\nB: {candidate}",
                }
            )
    # The manifest has lineage and provisional proposals; the review packet
    # has opaque variant IDs without the answer key or model identity.
    items.sort(key=lambda item: _digest(item["case_id"]))
    if len({item["case_id"] for item in items}) != len(items):
        raise ValueError("Duplicate draft review ID")
    return {
        **_stamp(),
        "schema": "potbot-semantic-dev-blind-review/1",
        "manifest_sha256": manifest()["manifest_sha256"],
        "items": items,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("manifest", help="Print pending draft cases and review register")
    sub.add_parser("blind", help="Print unlabelled draft relation packet for human review")
    prompt = sub.add_parser(
        "prompt", help="Print a separate draft prompt revision without inference"
    )
    prompt.add_argument("legacy_id")
    audit = sub.add_parser(
        "audit", help="Read a raw reply from stdin and audit without changing its score"
    )
    audit.add_argument("case_id")
    args = parser.parse_args(argv)
    try:
        if args.command == "manifest":
            output = manifest()
        elif args.command == "blind":
            output = blind_review_packet()
        elif args.command == "prompt":
            output = generation_prompt(args.legacy_id)
        else:
            output = audit_reply(args.case_id, sys.stdin.read())
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(output, indent=2, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
