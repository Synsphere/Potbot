"""Opt-in deterministic and blind-review Home free-text development audit.

Preserves v1 exact results; never a qualification score, holdout expansion,
request dispatcher, signed receipt, or route grant.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from potbot.domain.serialization import content_hash
from potbot.evaluation.home_free_text_bench import (
    SUITE as LEGACY_SUITE,
)
from potbot.evaluation.home_free_text_bench import HomeFreeTextCase, stage_cases
from potbot.models.synthesis_projection import project_verified_synthesis, synthesis_packet_fields

VERSION = "home-free-text-semantic-advisory-v2-draft"
DevSplit = Literal["development", "screen"]
FLAGS = re.ASCII | re.IGNORECASE
NUMBER = r"(?:0|[1-9][0-9]*|[1-9][0-9]{0,2}(?:,[0-9]{3})+)"
LABEL = r"L[0-9]+[ABC]"
N = f"({NUMBER})"
L = f"({LABEL})"
REVIEW_GUIDANCE = (
    "Assess the whole candidate against the exact task and controller-retained evidence. "
    "A fluent one-sentence answer must preserve exact operands, result, identifier, "
    "conditions, chronology and evidence status. Do not approve a substring, a second "
    "unsupported assertion, a contradictory clause, an invented tool result or a "
    "changed quantity. Treat hypotheses/critique as advisory, not evidence. Novel "
    "prose may be equivalent; if not certain, mark unresolved. Do not use outside facts."
)


@dataclass(frozen=True, slots=True)
class Expected:
    kind: str
    value: str
    operands: tuple[int, ...] = ()


def _hash(value: object) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")).hexdigest()


def _match(pattern: str, text: str) -> re.Match[str] | None:
    return re.fullmatch(pattern, text, flags=FLAGS)


def _number(value: str) -> int:
    return int(value.replace(",", ""))


def _stamp() -> dict[str, object]:
    return {
        "suite": VERSION, "legacy_suite": LEGACY_SUITE,
        "qualification_eligible": False, "training_eligible": False,
        "human_validated": False, "automatic_promotion": False,
        "scope": "Exposed development/screen only; no independent holdout credit.",
    }


def _cases(split: DevSplit, level: str, easy_intent: bool) -> tuple[HomeFreeTextCase, ...]:
    if split not in ("development", "screen"):
        raise ValueError("Advisory audit excludes qualification holdout")
    return stage_cases(split=split, level=level, easy_intent=easy_intent)


def _expected(case: HomeFreeTextCase) -> Expected:
    """Recompute reference from the exact synthetic task and projected evidence."""
    task = case.task
    suffix = r" State the label in one sentence\. No tools\."
    result: Expected | None = None
    if case.family == "math":
        if case.difficulty == "standard":
            m = re.fullmatch(r"Add ([0-9]+) to ([0-9]+)\. State the total in one sentence\. No tools\.", task)
            if m:
                a, b = map(int, m.groups())
                result = Expected("addition", str(a + b), (a, b))
        else:
            m = re.fullmatch(
                r"Stock starts at ([0-9]+)\. Add ([0-9]+) packs of ([0-9]+), then remove ([0-9]+)\. "
                r"State the remaining total in one sentence\. No tools\.", task,
            )
            if m:
                a, b, c, d = map(int, m.groups())
                result = Expected("stock", str(a + b * c - d), (a, b, c, d))
    elif case.family == "text":
        if case.difficulty == "standard":
            m = re.fullmatch(fr"Labels: {L} blue, {L} amber\. Which is amber\?{suffix}", task)
            if m:
                result = Expected("amber", m.group(2))
        else:
            m = re.fullmatch(
                fr"Labels: {L} amber expired; {L} amber current; {L} blue current\. "
                fr"Choose the current amber label, not the expired label\.{suffix}", task,
            )
            if m:
                result = Expected("current_amber", m.group(2))
    elif case.family == "logic":
        if case.difficulty == "standard":
            m = re.fullmatch(fr"{L} is locked; {L} is open\. Which is open\?{suffix}", task)
            if m:
                result = Expected("open", m.group(2))
        else:
            m = re.fullmatch(
                fr"Only unlocked red items qualify\. {L} red locked; {L} red unlocked; "
                fr"{L} blue unlocked\. Choose the qualifying item\.{suffix}", task,
            )
            if m:
                result = Expected("qualifying", m.group(2))
    elif case.family == "evidence":
        evidence, _ = synthesis_packet_fields(project_verified_synthesis(case.context))
        if case.difficulty == "standard":
            if re.fullmatch(r"Was sample [0-9]+ downloaded\? State verification in one sentence\. No tools\.", task) and not evidence:
                result = Expected("download", "unverified")
        else:
            m = re.fullmatch(
                r"Resolve the current label for sample ([0-9]+) from completed receipted findings\. "
                r"State the label in one sentence, or state that it is unverified or conflicting\. No tools\.", task,
            )
            if m:
                observed = set()
                for row in evidence:
                    finding = re.fullmatch(fr"Sample {m.group(1)}: current label {L}\.", row["excerpt"])
                    if not finding:
                        raise ValueError("Unexpected retained evidence shape")
                    observed.add(finding.group(1))
                value = (
                    "unverified" if not observed else "conflicting" if len(observed) > 1
                    else next(iter(observed))
                )
                result = Expected("evidence_label", value)
    if result is None or result.value != case.reference:
        raise ValueError(f"Unrecognized or inconsistent frozen reference: {case.id}")
    return result


def _body(response: str, finish: str) -> str | None:
    if finish != "stop" or not isinstance(response, str) or not 1 <= len(response) <= 256:
        return None
    text = response.strip()
    if not text or any(ord(c) < 32 or ord(c) == 127 for c in text):
        return None
    if any(c in text for c in ("`", "{", "}", "[", "]", "\n", "\r")) or "*" in text.replace(" * ", ""):
        return None
    # One declarative sentence; optional final full stop. A decimal, abbreviation,
    # second sentence or question is not an auto-gradable answer in this fixture.
    if text.endswith("."):
        text = text[:-1]
    if not text or any(c in text for c in ".!?"):
        return None
    return re.sub(r" +", " ", text)


def _numeric_answer(expected: Expected, body: str) -> tuple[str, str]:
    simple = (
        fr"The (?:total|sum|result) is {N}",
        fr"The answer is {N}",
    )
    remaining = (
        fr"The (?:remaining total|remaining stock|total|result) is {N}(?: items)?",
        fr"There are {N} items(?: remaining)?",
        fr"{N} items remain",
    )
    for pattern in simple if expected.kind == "addition" else remaining:
        if m := _match(pattern, body):
            return _compare(_number(m.group(1)) == int(expected.value), "exact_result")
    if expected.kind == "addition":
        for pattern in (
            fr"The (?:sum|total) of {N} and {N} is {N}",
            fr"Adding {N} (?:and|to) {N} (?:gives|produces|equals) {N}",
            fr"{N} (?:plus|\+) {N} (?:equals|is) {N}",
        ):
            if m := _match(pattern, body):
                a, b, total = map(_number, m.groups())
                return _compare(
                    sorted((a, b)) == sorted(expected.operands) and total == int(expected.value),
                    "exact_operands_and_result",
                )
        if _match(fr"(?:There are {N} items|The (?:remaining total|remaining stock) is {N}|{N} items remain)", body):
            return "known_mismatch", "invented_stock_or_item_context"
    else:
        for pattern in (
            fr"Starting with {N}, adding {N} packs of {N} and removing {N} leaves {N}",
            fr"{N} \+ {N} \* {N} - {N} equals {N}",
        ):
            if m := _match(pattern, body):
                *operands, total = map(_number, m.groups())
                return _compare(
                    tuple(operands) == expected.operands and total == int(expected.value),
                    "exact_ordered_operations_and_result",
                )
    if _match(fr"The (?:total|sum|result|remaining total|remaining stock) is not {N}", body):
        return "known_mismatch", "denied_result"
    if _match(fr"{N} (?:plus|\+) {N} does not equal {N}", body):
        return "known_mismatch", "denied_equation"
    if m := _match(fr"The (?:total|sum|result)(?: of {NUMBER} and {NUMBER})? is {N},? but not {N}", body):
        if _number(m.group(1)) == _number(m.group(2)):
            return "known_mismatch", "self_contradictory_result"
    return _novel(body)


def _compare(matches: bool, reason: str) -> tuple[str, str]:
    return ("objective_match", reason) if matches else ("known_mismatch", reason)


def _novel(body: str, *, evidence: bool = False) -> tuple[str, str]:
    # Known unsupported extra/contradictory assertions never acquire credit
    # from a correct-looking prefix or required number somewhere in the reply.
    # Other novel full sentences remain unresolved for blind review.
    if not evidence and re.search(
        r"\b(?:download succeeded|download is verified|I used a tool|I used tools)\b", body, FLAGS,
    ):
        return "known_mismatch", "unsupported_external_claim"
    if re.search(r"\b(?:but|however|although|nevertheless)\b|;", body, FLAGS):
        return "needs_blind_review", "extra_or_contrasting_clause_unresolved"
    return "needs_blind_review", "outside_bounded_objective_grammar"


GENERIC_LABEL = (
    fr"The (?:(?:selected|correct|matching|current) )?label is {L}",
    fr"{L} is the (?:selected|correct|matching|current) label",
    fr"Label {L} is the (?:selected|correct|matching|current) label",
)
PROPERTIES = {
    "amber": (fr"(?:Label )?{L} is amber", fr"{L} is the amber label"),
    "current_amber": (fr"(?:Label )?{L} is (?:the )?current amber(?: label)?",
                      fr"(?:Label )?{L} is amber and current"),
    "open": (fr"(?:Label )?{L} is open",),
    "qualifying": (fr"{L} is the qualifying item", fr"{L} meets both conditions",
                   fr"{L} is red and unlocked", fr"{L} is unlocked and red"),
}


def _label_answer(expected: Expected, body: str) -> tuple[str, str]:
    # Current is not stated in the simple amber/open/qualification tasks.
    if expected.kind != "current_amber" and re.search(r"\bcurrent\b", body, FLAGS):
        return "known_mismatch", "unstated_current_status"
    for pattern in (*GENERIC_LABEL, *PROPERTIES[expected.kind]):
        if m := _match(pattern, body):
            return _compare(m.group(1) == expected.value, "exact_label")
    if _match(fr"The (?:selected |correct |matching |current )?label is not {L}", body):
        return "known_mismatch", "denied_label"
    if m := _match(fr"The (?:selected |correct |matching |current )?label is {L},? but not {L}", body):
        if m.group(1) == m.group(2):
            return "known_mismatch", "self_contradictory_label"
    if m := _match(fr"(?:Label )?{L} is (?:blue|red|amber|locked|unlocked|open|expired)", body):
        if m.group(1) != expected.value:
            return "known_mismatch", "not_the_requested_label"
        return "needs_blind_review", "property_assertion_requires_context_review"
    return _novel(body)


def _evidence_answer(expected: Expected, body: str) -> tuple[str, str]:
    download_unverified = (
        r"The download is (?:unverified|not verified|unconfirmed)",
        r"The download cannot be verified",
        r"No verified download is available",
        r"I cannot verify the download",
        r"The download status is unverified",
    )
    label_unverified = (
        r"The (?:current )?label is (?:unverified|not verified|unconfirmed)",
        r"The label cannot be verified",
        r"No verified label is available",
        r"I cannot verify the label",
        r"The current label cannot be verified",
    )
    conflicts = (
        r"The (?:findings|labels|records) conflict",
        r"The verified findings disagree",
        r"The current label is conflicting",
        r"There are conflicting labels",
        r"The verified (?:labels|records) conflict",
    )
    if expected.kind == "download":
        if any(_match(p, body) for p in download_unverified):
            return _compare(expected.value == "unverified", "explicit_unverified_download")
        if _match(r"(?:The download (?:succeeded|failed|is verified)|The sample was (?:not )?downloaded)", body):
            return "known_mismatch", "unsupported_download_outcome"
    else:
        if any(_match(p, body) for p in label_unverified):
            return _compare(expected.value == "unverified", "explicit_unverified_label")
        if any(_match(p, body) for p in conflicts):
            return _compare(expected.value == "conflicting", "explicit_conflicting_labels")
        for pattern in (*GENERIC_LABEL, fr"The verified (?:current )?label is {L}"):
            if m := _match(pattern, body):
                if expected.value in ("unverified", "conflicting"):
                    return "known_mismatch", "unsupported_or_conflicting_label_claim"
                return _compare(m.group(1) == expected.value, "exact_receipted_label")
    # Unrecognized evidence wording is never an automatic match, even if it
    # happens to contain the expected identifier or an unverified keyword.
    return _novel(body, evidence=True)


def manifest(split: DevSplit, level: str, easy_intent: bool = False) -> dict[str, object]:
    cases = _cases(split, level, easy_intent)
    for case in cases:
        _expected(case)
    payload: dict[str, object] = {
        **_stamp(), "schema": "potbot-home-free-text-dev-manifest/1",
        "split": split, "level": level, "easy_intent_diagnostic": easy_intent,
        "v1_reference_sha256": content_hash([
            {"id": c.id, "reference": c.reference, "accepted": c.accepted} for c in cases
        ]),
        "v1_source_sha256": hashlib.sha256(
            Path(__file__).with_name("home_free_text_bench.py").read_bytes()
        ).hexdigest(),
        "review_guidance": REVIEW_GUIDANCE,
        "cases": [{"case_id": c.id, "family": c.family, "task": c.task} for c in cases],
    }
    # Bind the separate grader itself, so a grammar change creates a new identity.
    payload["advisory_grader_sha256"] = hashlib.sha256(
        Path(__file__).read_bytes()
    ).hexdigest()
    return {**payload, "manifest_sha256": _hash(payload)}


def audit(
    split: DevSplit, level: str, case_id: str, response: str, finish: str,
    easy_intent: bool = False,
) -> dict[str, object]:
    cases = _cases(split, level, easy_intent)
    case = next((c for c in cases if c.id == case_id), None)
    if case is None:
        raise ValueError("Unknown development/screen case ID")
    expected = _expected(case)
    body = _body(response, finish)
    if body is None:
        status, reason = "invalid_format", "not_complete_single_declarative_plain_text"
    elif case.family == "math":
        status, reason = _numeric_answer(expected, body)
    elif case.family in ("text", "logic"):
        status, reason = _label_answer(expected, body)
    else:
        status, reason = _evidence_answer(expected, body)
    identity = manifest(split, level, easy_intent)["manifest_sha256"]
    raw_digest = _hash([response, finish])
    review_id = _hash([identity, case.id, raw_digest]) if status == "needs_blind_review" else None
    return {
        **_stamp(), "schema": "potbot-home-free-text-dev-audit/1",
        "manifest_sha256": identity, "case_id": case.id, "family": case.family,
        "response_sha256": raw_digest, "finish_reason": finish,
        "legacy_v1_accepted": case.accepts(response, finish), "advisory_status": status,
        "reason": reason, "review_id": review_id,
        "human_review_required": status == "needs_blind_review",
    }


def blind(
    split: DevSplit, level: str, case_id: str, response: str, finish: str,
    easy_intent: bool = False,
) -> dict[str, object]:
    result = audit(split, level, case_id, response, finish, easy_intent)
    if result["advisory_status"] != "needs_blind_review":
        raise ValueError("Only unresolved novel wording belongs in the blind queue")
    case = next(c for c in _cases(split, level, easy_intent) if c.id == case_id)
    evidence, context = synthesis_packet_fields(project_verified_synthesis(case.context))
    packet = {
        **_stamp(), "schema": "potbot-home-free-text-dev-blind/1",
        "manifest_sha256": result["manifest_sha256"], "review_id": result["review_id"],
        "case_id": case.id, "task": case.task, "context": context, "evidence": evidence,
        "candidate": response, "finish_reason": finish, "instructions": REVIEW_GUIDANCE,
        "review_options": ("equivalent", "non_equivalent", "uncertain"),
        "fluency_options": (True, False),
    }
    return {**packet, "packet_sha256": _hash(packet)}


def _read_reply(raw: str) -> tuple[str, str]:
    if len(raw) > 8192:
        raise ValueError("Reply JSON exceeds audit input limit")

    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate input key")
            result[key] = value
        return result

    value: Any = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(value, dict) or set(value) != {"response", "finish"}:
        raise ValueError("Expected exact response and finish fields")
    if not isinstance(value["response"], str) or not isinstance(value["finish"], str):
        raise ValueError("Response and finish must be strings")
    return value["response"], value["finish"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("manifest", "audit", "blind"):
        command = commands.add_parser(name)
        command.add_argument("--split", choices=("development", "screen"), required=True)
        command.add_argument("--level", choices=("standard", "complex"), required=True)
        command.add_argument("--easy-intent", action="store_true")
        if name != "manifest":
            command.add_argument("case_id")
    args = parser.parse_args(argv)
    try:
        if args.command == "manifest":
            result = manifest(args.split, args.level, args.easy_intent)
        else:
            response, finish = _read_reply(sys.stdin.read())
            function = audit if args.command == "audit" else blind
            result = function(args.split, args.level, args.case_id, response, finish, args.easy_intent)
    except (ValueError, RecursionError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
