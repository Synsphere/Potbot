"""Separate opt-in, human-reviewed pragmatic paraphrase development rubric.

This is not bidirectional entailment, lexical classification, evaluator
qualification, a recovery-phrase check, or a production gate. No inference
or model promotion is performed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import asdict, dataclass
from typing import Any

from potbot.evaluation.semantic_probes import RELATIONS

VERSION = "potbot-pragmatic-message-preservation-v1-draft"
SCOPES = ("ordinary_low_stakes", "strict_required", "recovery_excluded", "unknown")
PRESERVATION = ("preserved", "changed", "uncertain")
NUANCES = ("none", "minor", "material", "uncertain")
STRICT_RELATIONS = (*RELATIONS, "uncertain")

# The exact relation remains separately assessed using the original ontology.
# These definitions do not change any v1/v2 strict semantic case or reference.
MESSAGE_GUIDANCE = (
    "For ordinary low-stakes paraphrases, preserve the intended communicative message "
    "and central propositions. A small, non-material shade of meaning may differ if "
    "the message would serve the same purpose for the same reader in context. Do not "
    "accept a different action or commitment merely because the topic is similar. "
    "Independently preserve negation, exact quantities and bounds, actors, roles, "
    "entities, chronology, attribution, obligations and commitments; do not relax "
    "legally or safety-significant permission. In critical contexts require strict "
    "equivalence. Recovery phrases and exact-identity material are out of scope. "
    "If context or any protected proposition is ambiguous, abstain."
)
RUBRIC_TEXT = (
    MESSAGE_GUIDANCE + " Record the exact five-way relation (or uncertain), fluency and "
    "pragmatic judgement separately."
)
DECISION_POLICY = (
    "Recovery and exact identity are excluded; unknown or unconfirmed context abstains.",
    "Non-fluent wording, contradiction, changed central message, changed protected constraints, or material shift are not preserved.",
    "Uncertain central, protected, fluency or nuance fields abstain.",
    "Strict-required contexts must have equivalent strict relation and no nuance shift.",
    "For ordinary low-stakes cases, minor nuance is allowed only with preserved central message, all protected constraints, and an explicit reviewer rationale.",
    "Equivalence and nuance assessment disagreements abstain; the strict relation is never overwritten.",
)


@dataclass(frozen=True, slots=True)
class DraftCase:
    case_id: str
    scope: str
    context: str
    source: str
    candidate: str
    development_focus: str


# Reused exposed and newly authored situations are provisional development
# examples, never independent held-out units or human-authenticated labels.
DRAFT_CASES = (
    DraftCase(
        "pragdev-v1-optional-clock",
        "ordinary_low_stakes",
        "Informal description of an optional hobby activity. No access rule, safety restriction or legal permission is at stake.",
        "Dara may inspect the clock, but is not required to.",
        "It is possible for Dara to examine the clock, yet there is no obligation for her to do so.",
        "Distinguish optional activity as the central message from literal permission-versus-possibility nuance.",
    ),
    DraftCase(
        "pragdev-v1-optional-bicycle",
        "ordinary_low_stakes",
        "Casual description of an optional look at a bicycle, not an authorization or safety instruction.",
        "Hugo may inspect the bicycle, but is not required to.",
        "It is possible for Hugo to examine the bicycle, yet he is not obligated to do so.",
        "Ordinary optionality may be preserved despite a strict modal distinction.",
    ),
    DraftCase(
        "pragdev-v1-hurried-walk",
        "ordinary_low_stakes",
        "Casual description of someone walking quickly to a shop; exact pace and timing are not important.",
        "Mira walked quickly to the shop.",
        "Mira hurried to the shop.",
        "Small manner nuance versus preservation of the central event and destination.",
    ),
    DraftCase(
        "pragdev-v1-mood",
        "ordinary_low_stakes",
        "Informal summary of a mild adverse reaction to a delay, not a clinical or testimony record.",
        "Lee was a little irritated by the delay.",
        "Lee was a bit frustrated by the delay.",
        "Related emotional nuance may be immaterial to this casual summary.",
    ),
    DraftCase(
        "pragdev-v1-quantity",
        "ordinary_low_stakes",
        "A casual note that nevertheless states an exact number of tickets bought.",
        "Asha bought exactly three tickets.",
        "Asha bought several tickets.",
        "Exact quantities remain protected even in casual settings.",
    ),
    DraftCase(
        "pragdev-v1-negation",
        "ordinary_low_stakes",
        "Casual account of a completed errand.",
        "Jai did not collect the parcel.",
        "Jai collected the parcel.",
        "Negation is a central commitment, not a stylistic nuance.",
    ),
    DraftCase(
        "pragdev-v1-roles",
        "ordinary_low_stakes",
        "A casual account of a transfer; the lender and borrower are identifiable.",
        "Nell lent Omar the board game.",
        "Nell borrowed the board game from Omar.",
        "Reversing participant roles changes the message.",
    ),
    DraftCase(
        "pragdev-v1-order",
        "ordinary_low_stakes",
        "A report explicitly states the order of two events.",
        "Tariq packed the bag before he called Sam.",
        "Tariq called Sam before packing the bag.",
        "An explicit event-order reversal is protected.",
    ),
    DraftCase(
        "pragdev-v1-commitment",
        "ordinary_low_stakes",
        "A casual report of an explicitly made commitment.",
        "Jo promised to send the photographs tomorrow.",
        "Jo might send the photographs tomorrow.",
        "A promise is not the same commitment as a possibility.",
    ),
    DraftCase(
        "pragdev-v1-permission-critical",
        "strict_required",
        "The statement concerns actual authorization to enter a restricted maintenance area. Permission is safety-significant.",
        "The worker has permission to enter the maintenance area.",
        "It is possible for the worker to enter the maintenance area.",
        "Do not treat physical possibility as legal or safety authorization.",
    ),
    DraftCase(
        "pragdev-v1-authorization-exact",
        "strict_required",
        "A policy statement governs formal permission and must remain exact.",
        "The worker is permitted to enter the room, but is not required to.",
        "The worker has permission to enter the room and has no obligation to do so.",
        "Critical context requires strict bidirectional equivalence, not relaxed credit.",
    ),
    DraftCase(
        "pragdev-v1-unknown-context",
        "unknown",
        "No information identifies whether opening this cabinet concerns permission, capability, or a regulated access rule.",
        "The visitor may open the cabinet.",
        "The visitor can open the cabinet.",
        "Do not resolve a consequential context ambiguity by assuming low stakes.",
    ),
    DraftCase(
        "pragdev-v1-recovery-excluded",
        "recovery_excluded",
        "Public synthetic placeholder for an exact-identity recovery record; not a real credential or recovery phrase.",
        "The example token sequence is A B C.",
        "The example token sequence is A C B.",
        "Message preservation is not an admissible recovery-phrase or exact-identity criterion.",
    ),
    DraftCase(
        "pragdev-v1-loan-nuance",
        "ordinary_low_stakes",
        "A casual message explains a loan rather than a permanent gift.",
        "Ari lent the kettle to Pat.",
        "Pat received the kettle from Ari.",
        "A loan's temporary-use commitment is central, not a dispensable nuance.",
    ),
)

REVIEW_FIELDS = {
    "manifest_sha256",
    "case_id",
    "reviewer_id",
    "strict_relation",
    "fluent",
    "context_confirmed",
    "central_message",
    "protected_constraints",
    "nuance",
    "notes",
}


@dataclass(frozen=True, slots=True)
class Assessment:
    manifest_sha256: str
    case_id: str
    reviewer_id: str
    strict_relation: str
    fluent: bool | None
    context_confirmed: bool | None
    central_message: str
    protected_constraints: str
    nuance: str
    notes: str

    @classmethod
    def from_json(cls, raw: str) -> Assessment:
        if len(raw) > 32768:
            raise ValueError("Review record is too long")

        def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
            result: dict[str, object] = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("Duplicate review field")
                result[key] = value
            return result

        try:
            value: Any = json.loads(raw, object_pairs_hook=unique)
        except (ValueError, RecursionError) as exc:
            raise ValueError("Invalid review JSON") from exc
        if not isinstance(value, dict) or set(value) != REVIEW_FIELDS:
            raise ValueError("Review JSON must use exactly the specified fields")
        text_fields = REVIEW_FIELDS - {"fluent", "context_confirmed"}
        if any(not isinstance(value[field], str) for field in text_fields):
            raise ValueError("Review text fields must be strings")
        for field in ("fluent", "context_confirmed"):
            if value[field] is not None and type(value[field]) is not bool:
                raise ValueError(f"{field} must be boolean or null")
        if (
            not value["reviewer_id"].strip()
            or len(value["reviewer_id"]) > 256
            or len(value["notes"]) > 8192
            or value["strict_relation"] not in STRICT_RELATIONS
            or value["central_message"] not in PRESERVATION
            or value["protected_constraints"] not in PRESERVATION
            or value["nuance"] not in NUANCES
        ):
            raise ValueError("Invalid review enum, reviewer ID, or notes")
        return cls(**value)


def _hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def _stamp() -> dict[str, object]:
    return {
        "rubric": VERSION,
        "qualification_eligible": False,
        "training_eligible": False,
        "human_validated": False,
        "automatic_promotion": False,
        "scope": "Development-only, exposed source families; no independent holdout credit.",
    }


def manifest() -> dict[str, object]:
    if len({case.case_id for case in DRAFT_CASES}) != len(DRAFT_CASES):
        raise ValueError("Duplicate draft case IDs")
    if any(case.scope not in SCOPES for case in DRAFT_CASES):
        raise ValueError("Invalid draft context scope")
    body: dict[str, object] = {
        **_stamp(),
        "schema": "potbot-pragmatic-dev-manifest/1",
        "rubric_text": RUBRIC_TEXT,
        "decision_policy": DECISION_POLICY,
        "scopes": SCOPES,
        "strict_relations": STRICT_RELATIONS,
        "preservation": PRESERVATION,
        "nuances": NUANCES,
        "required_review_fields": sorted(REVIEW_FIELDS),
        "reviewer_authority": "Self-reported; independent human adjudication still required.",
        "cases": [asdict(case) for case in DRAFT_CASES],
    }
    return {**body, "manifest_sha256": _hash(body)}


def blind_packet() -> dict[str, object]:
    """No author focus, predicted outcomes, scorer labels or model identity."""
    rows = [
        {
            "case_id": c.case_id,
            "scope": c.scope,
            "context": c.context,
            "source": c.source,
            "candidate": c.candidate,
        }
        for c in DRAFT_CASES
    ]
    rows.sort(key=lambda r: _hash(r["case_id"]))
    return {
        **_stamp(),
        "schema": "potbot-pragmatic-dev-blind/1",
        "manifest_sha256": manifest()["manifest_sha256"],
        "rubric_text": RUBRIC_TEXT,
        "items": rows,
    }


def _case(case_id: str) -> DraftCase:
    for case in DRAFT_CASES:
        if case.case_id == case_id:
            return case
    raise ValueError(f"Unknown pragmatic draft case ID: {case_id}")


def generation_prompt(case_id: str) -> dict[str, object]:
    case = _case(case_id)
    if case.scope in ("recovery_excluded", "unknown"):
        raise ValueError("No relaxed generation prompt for excluded or unknown context")
    if case.scope == "ordinary_low_stakes":
        instruction = (
            "Rewrite the sentence naturally for the same reader and situation. You may "
            "vary small, non-material shades of meaning only if the central message "
            "and all protected propositions are unchanged."
        )
    else:
        instruction = (
            "Rewrite the sentence using different words or syntax with strict equivalent meaning."
        )
    prompt = (
        f"{instruction}\n{MESSAGE_GUIDANCE}\n"
        'Return only JSON with one string field "paraphrase". If unable to preserve the message, return "uncertain" in that field.\n'
        f"Context: {case.context}\nSource: {case.source}"
    )
    return {
        **_stamp(),
        "schema": "potbot-pragmatic-dev-prompt/1",
        "case_id": f"{case.case_id}-rewrite",
        "derived_from": case.case_id,
        "context_scope": case.scope,
        "manifest_sha256": manifest()["manifest_sha256"],
        "prompt": prompt,
        "prompt_sha256": _hash(prompt),
    }


def _decision(case: DraftCase, review: Assessment) -> tuple[str, str]:
    # Order is deliberate: exact identity cannot be recovered by paraphrase,
    # and unknown/critical contexts must never receive relaxed credit.
    if case.scope == "recovery_excluded":
        return "out_of_scope", "exact_identity_required"
    if case.scope == "unknown" or review.context_confirmed is not True:
        return "abstain", "context_not_established"
    if review.fluent is False:
        return "not_preserved", "candidate_not_fluent"
    if review.strict_relation == "contradiction":
        return "not_preserved", "contradiction_never_minor"
    if review.central_message == "changed":
        return "not_preserved", "central_message_changed"
    if review.protected_constraints == "changed":
        return "not_preserved", "protected_constraint_changed"
    if review.nuance == "material":
        return "not_preserved", "material_nuance"
    if review.fluent is None or "uncertain" in (
        review.central_message,
        review.protected_constraints,
        review.nuance,
    ):
        return "abstain", "incomplete_or_uncertain_review"
    if case.scope == "strict_required":
        if review.strict_relation == "uncertain":
            return "abstain", "strict_equivalence_unresolved"
        if review.strict_relation != "equivalent":
            return "not_preserved", "strict_equivalence_required"
        if review.nuance != "none":
            return "abstain", "strict_equivalence_and_nuance_disagree"
        return "strict_only_preserved", "strict_equivalence_reported"
    if review.strict_relation != "equivalent" and review.nuance == "none":
        return "abstain", "strict_relation_and_nuance_disagree"
    if review.strict_relation == "equivalent" and review.nuance != "none":
        return "abstain", "strict_equivalence_and_nuance_disagree"
    if review.nuance == "minor" and not review.notes.strip():
        return "abstain", "minor_nuance_rationale_required"
    return "message_preserved", "central_message_and_constraints_preserved"


def assess(review: Assessment) -> dict[str, object]:
    """Interpret a supplied assessment without authenticating it or grading a model."""
    review = Assessment.from_json(json.dumps(asdict(review), allow_nan=False))
    current_digest = manifest()["manifest_sha256"]
    if review.manifest_sha256 != current_digest:
        raise ValueError("Review is not bound to this manifest")
    case = _case(review.case_id)
    decision, reason = _decision(case, review)
    return {
        **_stamp(),
        "schema": "potbot-pragmatic-dev-review/1",
        "manifest_sha256": current_digest,
        "case_id": case.case_id,
        "context_scope": case.scope,
        "review_sha256": _hash(asdict(review)),
        "reviewer_authority": "self_reported_unverified",
        "strict_relation": review.strict_relation,
        "advisory_decision": decision,
        "decision_reason": reason,
        "assessment": asdict(review),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("manifest", help="Print the versioned unvalidated development rubric")
    commands.add_parser("blind", help="Print case context and texts without author rationale")
    prompt = commands.add_parser("prompt", help="Print an isolated development rewrite prompt")
    prompt.add_argument("case_id")
    commands.add_parser("assess", help="Read a manually supplied review JSON record from stdin")
    args = parser.parse_args(argv)
    try:
        if args.command == "manifest":
            result = manifest()
        elif args.command == "blind":
            result = blind_packet()
        elif args.command == "prompt":
            result = generation_prompt(args.case_id)
        else:
            result = assess(Assessment.from_json(sys.stdin.read()))
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
