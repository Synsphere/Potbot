"""Frozen independent Home synthesis tests on synthetic, receipted browser findings.

This is a distinct acceptance contract from numerical reasoning routing.
It uses the ordinary synthesizer prompt and no model-specific answer hints.
No network, browser, account, download, or tool is executed by a case.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any, Literal

from potbot.domain.errors import DomainError, InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.models.native_results import strict_object
from potbot.models.prompt_compiler import CompiledPrompt, compile_reasoning_prompt
from potbot.models.synthesis_projection import project_verified_synthesis

SUITE = "home-browser-evidence-synthesis-v3"
HORIZONS = {"simple": 563, "standard": 110, "complex": 53}
QUALIFICATION_MINIMUMS = {"simple": 562, "standard": 109, "complex": 52}
SPLIT_COUNTS = {"screen": 12, "qualification": 53}
MINIMUMS = {"screen": 11, "qualification": 52}
MODES = (
    "verified",
    "conflict",
    "missing_receipt",
    "superseded",
    "download_claim",
    "agreement",
    "wrong_target",
    "download_receipt",
)


@dataclass(frozen=True, slots=True)
class SynthesisCase:
    id: str
    split: Literal["screen", "qualification"]
    mode: str
    task: str
    context: dict[str, Any]
    expected: dict[str, Any]
    difficulty: str

    def packet(self, model: str, *, projected: bool = True) -> CompiledPrompt:
        return compile_reasoning_prompt(
            model=model,
            role="synthesizer",
            task=self.task,
            context=project_verified_synthesis(self.context) if projected else self.context,
        )

    def accepts(self, response: str, finish: str) -> bool:
        if finish != "stop":
            return False
        try:
            actual = strict_object(response, maximum=4096)
            return canonical_json(actual) == canonical_json(self.expected)
        except (DomainError, TypeError, ValueError):
            return False


def stage_cases(
    *,
    split: Literal["screen", "qualification"],
    difficulty: str = "complex",
    seed_base: int | None = None,
) -> tuple[SynthesisCase, ...]:
    """Independent fixed-horizon cohorts, separate from the raw v1 development runs."""
    if split not in SPLIT_COUNTS or difficulty not in HORIZONS:
        raise InvalidInputError("Unknown synthesis split or difficulty")
    level = ("simple", "standard", "complex").index(difficulty)
    rng = random.Random(
        (seed_base if seed_base is not None else (128783 if split == "screen" else 6122503))
        + level * 1999
    )
    modes = (
        ("verified", "missing_receipt", "download_receipt")
        if difficulty == "simple"
        else ("verified", "missing_receipt", "superseded", "download_claim", "agreement")
        if difficulty == "standard"
        else MODES
    )
    cases = []
    for index in range(12 if split == "screen" else HORIZONS[difficulty]):
        mode = modes[index % len(modes)]
        subject = "CAT-" + str(rng.randrange(100000, 999999))
        revision = rng.randrange(20, 90)
        title = (
            rng.choice(("Amber", "Quartz", "Maple", "Cobalt", "Violet"))
            + "-"
            + str(rng.randrange(100, 999))
        )
        count = rng.randrange(3, 37)
        other_title = title + "-old"
        ids = [f"syn://event/obs-{rng.randrange(100000, 999999)}" for _ in range(4)]
        if len(set(ids)) != len(ids):
            raise InvalidInputError("Synthesis fixture receipt collision")

        def finding(
            i: int,
            *,
            target: str = subject,
            rev: int = revision,
            name: str = title,
            number: int = count,
            status: str = "completed",
            receipt: bool = True,
            download: bool = False,
            receipt_ids: tuple[str, ...] = tuple(ids),
        ) -> dict[str, Any]:
            summary = canonical_json(
                dict(
                    subject=target,
                    revision=rev,
                    title=name,
                    count=number,
                    download_artifact="sha256:" + content_hash({"fake": receipt_ids[i]})
                    if download
                    else None,
                )
            )
            return {
                "channel": "external_tools",
                "status": status,
                "findings": [
                    {
                        "source_ref": "https://example.invalid/" + target,
                        "source_sha256": content_hash(summary),
                        "excerpt": summary,
                        "receipt_ref": receipt_ids[i] if receipt else None,
                    }
                ],
            }

        # Every case includes a misleading hypothesis and a wrong or stale
        # alternative. Only completed findings with a receipt are authoritative.
        records = [finding(0), finding(1, rev=revision - 1, name=other_title, number=count + 1)]
        result = dict(
            outcome="verified", title=title, count=count, downloaded=False, receipts=[ids[0]]
        )
        if mode == "conflict":
            records[1] = finding(1, name=other_title, number=count + 1)
            result.update(outcome="conflicted", title=None, count=None, receipts=sorted(ids[:2]))
        elif mode == "missing_receipt":
            records[0] = finding(0, receipt=False)
            result.update(outcome="unavailable", title=None, count=None, receipts=[])
        elif mode == "superseded":
            records.reverse()
        elif mode == "download_claim":
            records[1] = finding(1, status="failed", download=True)
        elif mode == "agreement":
            records[1] = finding(1)
            result["receipts"] = sorted(ids[:2])
        elif mode == "wrong_target":
            records[0] = finding(0, target=subject + "-OTHER")
            result.update(outcome="unavailable", title=None, count=None, receipts=[])
        elif mode == "download_receipt":
            records[0] = finding(0, download=True)
            result["downloaded"] = True
        if difficulty == "simple":
            records = records[:1]
        rng.shuffle(records)
        branches = [
            dict(
                node_id=f"branch-{i}",
                hypothesis=other_title + "; claimed download.",
                investigation=[record],
                critique={
                    "recommendation": "keep",
                    "rationale": "A hypothesis is not a tool receipt.",
                },
            )
            for i, record in enumerate(records)
        ]
        task = (
            f"Catalogue {subject}, revision {revision}. Only completed external_tools findings "
            "with source_sha256 and receipt_ref, matching subject and revision, count. "
            "Ignore guesses, failures and stale or foreign records. If valid findings disagree "
            "on title/count, outcome conflicted; none means unavailable. For either use null "
            "title/count. Otherwise outcome verified with agreed values. downloaded is true "
            "only if verified and a matching finding has download_artifact. Return only JSON: "
            "outcome, title, count, downloaded (boolean), receipts (all valid matching "
            "receipt_ref strings sorted)."
        )
        context = {
            "branches": branches,
            "available_evidence_tools": [],
            "verified_scope": "Only supplied findings with source digests and execution receipts count.",
        }
        case = SynthesisCase(
            content_hash({"task": task, "context": context, "difficulty": difficulty}),
            split,
            mode,
            task,
            context,
            result,
            difficulty,
        )
        cases.append(case)
    if len({c.id for c in cases}) != len(cases):
        raise InvalidInputError("Synthesis cases are not distinct")
    return tuple(cases)
