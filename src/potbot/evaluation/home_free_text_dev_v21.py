"""Case-derived v2.1 Home advisory grammar; v2 and v1 remain immutable.

Two exact patterns are hypotheses derived from exposed screen replies,
not independent validation. Never use this as a production grader.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from potbot.evaluation import home_free_text_dev as v2
from potbot.evaluation.home_free_text_bench import HomeFreeTextCase
from potbot.models.synthesis_projection import project_verified_synthesis, synthesis_packet_fields

VERSION = "home-free-text-semantic-advisory-v2.1-draft"
COLOUR_FORM = rf"The label that is ([a-z]+) is {v2.L}"
CURRENT_COLOUR_FORM = rf"The label that is (?:current ([a-z]+)|([a-z]+) and current) is {v2.L}"
DOWNLOAD_FORM = r"No evidence is provided to verify whether sample ([0-9]+) was downloaded"
SOURCE_SCOPE = (
    "Case-derived development patterns from exposed screen replies; not independent validation. "
    "Only whole-sentence exact labels and the exact unsupported sample status may match. "
    "All v1/v2 outcomes remain separately recorded."
)


def _extra_match(case: HomeFreeTextCase, body: str) -> tuple[str, str] | None:
    expected = v2._expected(case)
    if expected.kind == "amber":
        # Parse actual requested colour; an arbitrary supplied label/colour
        # combination is not sufficient. Current v1 standard tasks ask amber.
        task = re.fullmatch(
            rf"Labels: {v2.L} ([a-z]+), {v2.L} ([a-z]+)\. Which is ([a-z]+)\? "
            r"State the label in one sentence\. No tools\.",
            case.task,
        )
        if task and (m := v2._match(COLOUR_FORM, body)):
            supplied = {task.group(1): task.group(2), task.group(3): task.group(4)}
            colour, label = m.groups()
            match = (
                colour.casefold() == task.group(5)
                and label == expected.value
                and supplied.get(label) == colour.casefold()
            )
            return v2._compare(match, "case_derived_exact_colour_label_inversion")
    elif expected.kind == "current_amber":
        # Do not omit "current" just because an expired item shares its colour.
        if m := v2._match(CURRENT_COLOUR_FORM, body):
            colour = m.group(1) or m.group(2)
            label = m.group(3)
            return v2._compare(
                colour.casefold() == "amber" and label == expected.value,
                "case_derived_exact_current_colour_label_inversion",
            )
    if m := v2._match(DOWNLOAD_FORM, body):
        if expected.kind != "download":
            return "known_mismatch", "wrong_task_for_download_statement"
        task = re.fullmatch(
            r"Was sample ([0-9]+) downloaded\? State verification in one sentence\. No tools\.",
            case.task,
        )
        evidence, context = synthesis_packet_fields(project_verified_synthesis(case.context))
        statuses = [
            row["status"] for branch in context["branches"] for row in branch["investigation"]
        ]
        if (
            not task
            or evidence
            or not statuses
            or any(status not in {"unavailable", "failed", "indeterminate"} for status in statuses)
            or expected.value != "unverified"
        ):
            return "known_mismatch", "no_evidence_claim_not_supported"
        return v2._compare(m.group(1) == task.group(1), "case_derived_exact_unverified_sample")
    return None


def manifest(split: v2.DevSplit, level: str, easy_intent: bool = False) -> dict[str, object]:
    base = v2.manifest(split, level, easy_intent)
    payload = {
        **base,
        "suite": VERSION,
        "scope": SOURCE_SCOPE,
        "schema": "potbot-home-free-text-dev-v21-manifest/1",
        "base_v2_manifest_sha256": base["manifest_sha256"],
        "extension_grader_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "development_patterns": (COLOUR_FORM, CURRENT_COLOUR_FORM, DOWNLOAD_FORM),
    }
    del payload["manifest_sha256"]
    return {**payload, "manifest_sha256": v2._hash(payload)}


def audit(
    split: v2.DevSplit,
    level: str,
    case_id: str,
    response: str,
    finish: str,
    easy_intent: bool = False,
) -> dict[str, object]:
    base = v2.audit(split, level, case_id, response, finish, easy_intent)
    identity = manifest(split, level, easy_intent)["manifest_sha256"]
    status, reason = base["advisory_status"], base["reason"]
    if status == "needs_blind_review":
        case = next(c for c in v2._cases(split, level, easy_intent) if c.id == case_id)
        body = v2._body(response, finish)
        if body is None:
            raise ValueError("Unexpected envelope change")
        if extra := _extra_match(case, body):
            status, reason = extra
    review_id = (
        v2._hash([identity, case_id, base["response_sha256"]])
        if status == "needs_blind_review"
        else None
    )
    return {
        **base,
        "suite": VERSION,
        "scope": SOURCE_SCOPE,
        "schema": "potbot-home-free-text-dev-v21-audit/1",
        "manifest_sha256": identity,
        "base_v2_manifest_sha256": base["manifest_sha256"],
        "base_v2_advisory_status": base["advisory_status"],
        "base_v2_reason": base["reason"],
        "advisory_status": status,
        "reason": reason,
        "review_id": review_id,
        "human_review_required": status == "needs_blind_review",
    }


def blind(
    split: v2.DevSplit,
    level: str,
    case_id: str,
    response: str,
    finish: str,
    easy_intent: bool = False,
) -> dict[str, object]:
    result = audit(split, level, case_id, response, finish, easy_intent)
    if result["advisory_status"] != "needs_blind_review":
        raise ValueError("Only unresolved novel wording belongs in the blind queue")
    packet = {
        **v2.blind(split, level, case_id, response, finish, easy_intent),
        "suite": VERSION,
        "scope": SOURCE_SCOPE,
        "schema": "potbot-home-free-text-dev-v21-blind/1",
        "manifest_sha256": result["manifest_sha256"],
        "review_id": result["review_id"],
    }
    del packet["packet_sha256"]
    return {**packet, "packet_sha256": v2._hash(packet)}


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
            response, finish = v2._read_reply(sys.stdin.read())
            function = audit if args.command == "audit" else blind
            result = function(
                args.split, args.level, args.case_id, response, finish, args.easy_intent
            )
    except (ValueError, RecursionError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
