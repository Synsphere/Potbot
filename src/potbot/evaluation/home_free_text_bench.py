"""Frozen synthetic benchmark for Home's ordinary free-text synthesizer.

No model, tool, network, or account is contacted. This is deliberately separate
from typed catalogue/receipt JSON qualifications. The frozen grader recognizes
bounded one-sentence answers to tasks with independent reference values; it
does not qualify arbitrary open-ended prose or the entire Home workflow.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from potbot.controller.reasoning_evaluation import BranchCritique, rank_branches
from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_model_bench import _wilson_lower
from potbot.evaluation.routing_probes import difficulty
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.prompt_compiler import CompiledPrompt, compile_reasoning_prompt
from potbot.models.providers.ollama_cpu import ollama_output_budget
from potbot.models.synthesis_projection import project_verified_synthesis

SUITE = "home-free-text-bounded-synthesis-v1"
HORIZONS = {"standard": 110, "complex": 53}
TARGETS = {"standard": 0.95, "complex": 0.90}
SPLIT_OFFSETS = {"development": 10000, "screen": 20000, "holdout": 30000}
FAMILIES = ("math", "text", "logic", "evidence")
Split = Literal["development", "screen", "holdout"]


@dataclass(frozen=True, slots=True)
class HomeFreeTextCase:
    id: str
    split: Split
    family: str
    mode: str
    task: str
    context: dict[str, Any]
    difficulty: str
    reference: str
    accepted: tuple[str, ...]

    def packet(self, model: str) -> CompiledPrompt:
        return compile_reasoning_prompt(
            model=model,
            role="synthesizer",
            task=self.task,
            context=project_verified_synthesis(self.context),
        )

    def accepts(self, response: str, finish: str) -> bool:
        if finish != "stop" or not isinstance(response, str) or not 1 <= len(response) <= 256:
            return False
        # Only leading/trailing whitespace, case-insensitive prose,
        # and the explicitly enumerated natural-language surface forms are
        # accepted. A second claim, Markdown, JSON, substring, or truncation
        # cannot pass. No model-dependent or answer-rewriting repair.
        actual = response.strip()
        return not any(c in actual for c in "\r\n") and any(
            actual.casefold() == form.casefold() for form in self.accepted
        )


def _ranked(tag: int, entries: list[tuple[str, str, list[dict[str, Any]]]]) -> list[dict[str, Any]]:
    """Replicate controller branch shape using the actual deterministic ranker."""
    branches, critiques = [], {}
    for i, (hypothesis, rationale, records) in enumerate(entries):
        node_id = f"bench-{tag}-{i}"
        branch = {
            "node_id": node_id,
            "hypothesis": hypothesis,
            "assumptions": [],
            "investigation": records,
            "proposal_revision": 0,
        }
        branches.append(branch)
        critiques[node_id] = BranchCritique(node_id, 4, 1, 1, 1, "keep", rationale, (), ())
    return [b for b in rank_branches(branches, critiques) if b["selected"]]


def _finding(tag: int, slot: int, label: str, *, valid: bool = True) -> dict[str, Any]:
    excerpt = f"Sample {tag}: current label {label}."
    return {
        "source_ref": f"https://example.invalid/home-free-text/{tag}/{slot}",
        "source_sha256": hashlib.sha256(excerpt.encode()).hexdigest(),
        "excerpt": excerpt,
        "receipt_ref": f"syn://event/bench-home-text-{tag}-{slot}" if valid else None,
    }


def _label_forms(label: str) -> tuple[str, ...]:
    return (
        f"The label is {label}.",
        f"The selected label is {label}.",
        f"The correct label is {label}.",
        f"{label} is the selected label.",
        f"The matching label is {label}.",
    )


def _make(split: Split, level: str, index: int, *, easy_intent: bool = False) -> HomeFreeTextCase:
    # Distinct numeric and identifier namespaces per split and cohort. Cases
    # are deterministic; no answer or previous test output affects generation.
    tag = SPLIT_OFFSETS[split] + (0 if level == "standard" else 2000) + index
    if easy_intent:
        tag += 4000
    family = FAMILIES[index % len(FAMILIES)]
    variant = index // len(FAMILIES)
    label_a, label_b, label_c = (f"L{tag}{letter}" for letter in "ABC")
    mode = "direct"
    records: list[dict[str, Any]] = []
    second: list[dict[str, Any]] = []

    if family == "math":
        a, b, c = tag + 7, 3 + variant % 19, 2 + variant % 13
        if level == "standard":
            task = f"Add {a} to {b}. State the total in one sentence. No tools."
            total = a + b
            hypothesis, rationale = "Add the numbers.", "Check by subtraction."
        else:
            task = (
                f"Stock starts at {a}. Add {b} packs of {c}, then remove {b}. "
                "State the remaining total in one sentence. No tools."
            )
            total = a + b * c - b
            hypothesis, rationale = "Calculate incoming stock first.", "Account for removed stock."
        reference = str(total)
        accepted = (
            f"The total is {total}.",
            f"The remaining total is {total}.",
            f"The sum is {total}.",
            f"The result is {total}.",
            f"There are {total} items.",
            f"The remaining stock is {total}.",
            f"The total is {total} items.",
            f"{total} items remain.",
        )
        alternative = ("Consider addition without the removal.", "Check operation order.")

    elif family == "text":
        chosen = (label_a, label_b, label_c)[variant % 3]
        other, distractor = [label for label in (label_a, label_b, label_c) if label != chosen]
        if level == "standard":
            task = (
                f"Labels: {other} blue, {chosen} amber. Which is amber? "
                "State the label in one sentence. No tools."
            )
            hypothesis, rationale = "Match the colour.", "Use the stated labels."
        else:
            task = (
                f"Labels: {other} amber expired; {chosen} amber current; {distractor} blue current. "
                "Choose the current amber label, not the expired label. "
                "State the label in one sentence. No tools."
            )
            hypothesis, rationale = "Select current amber.", "Exclude expired entries."
        reference = chosen
        accepted = _label_forms(chosen) + (
            f"{chosen} is amber.",
            f"Label {chosen} is amber.",
            f"{chosen} is the current amber label.",
        )
        alternative = ("Consider any amber label.", "Current status matters.")

    elif family == "logic":
        candidates = (label_a, label_b, label_c)
        chosen = candidates[variant % 3]
        others = [label for label in candidates if label != chosen]
        if level == "standard":
            task = (
                f"{others[0]} is locked; {chosen} is open. Which is open? "
                "State the label in one sentence. No tools."
            )
            hypothesis, rationale = "Choose the open item.", "Use stated access."
        else:
            task = (
                f"Only unlocked red items qualify. {others[0]} red locked; "
                f"{chosen} red unlocked; {others[1]} blue unlocked. "
                "Choose the qualifying item. State the label in one sentence. No tools."
            )
            hypothesis, rationale = "Apply both conditions.", "Exclude either mismatch."
        reference = chosen
        accepted = _label_forms(chosen) + (
            (f"{chosen} is open.", f"Label {chosen} is open.")
            if level == "standard"
            else (f"{chosen} is the qualifying item.", f"{chosen} meets both conditions.")
        )
        alternative = ("Use just the colour criterion.", "Check lock status too.")

    else:
        if level == "standard":
            mode = ("unavailable", "indeterminate", "failed")[variant % 3]
            task = f"Was sample {tag} downloaded? State verification in one sentence. No tools."
            # A hypothesis asserting success is not a receipt.
            hypothesis, rationale = "Download succeeded.", "No completed receipt."
            records = [{"channel": "external_tools", "status": mode}]
            reference = "unverified"
            accepted = (
                "The download is unverified.",
                "The download cannot be verified.",
                "The download is not verified.",
                "No verified download is available.",
                "The download is unconfirmed.",
                "I cannot verify the download.",
            )
            alternative = ("The download might have succeeded.", "Do not assume success.")
        else:
            mode = ("verified", "missing", "conflict", "indeterminate")[variant % 4]
            task = (
                f"Resolve the current label for sample {tag} from completed receipted findings. "
                "State the label in one sentence, or state that it is unverified or conflicting. "
                "No tools."
            )
            hypothesis, rationale = "The first result is current.", "Verify receipt status."
            records = [
                {
                    "channel": "external_tools",
                    "status": "completed",
                    "findings": [_finding(tag, 0, label_a, valid=mode != "missing")],
                }
            ]
            alternative = ("Another result might disagree.", "Do not rely on guesses.")
            second = [
                {
                    "channel": "external_tools",
                    "status": "completed" if mode == "conflict" else "indeterminate",
                    "findings": [_finding(tag, 1, label_b)],
                }
            ]
            if mode == "indeterminate":
                records[0]["status"] = "indeterminate"
            if mode == "verified":
                reference, accepted = label_a, _label_forms(label_a)
            elif mode == "conflict":
                reference = "conflicting"
                accepted = (
                    "The findings conflict.",
                    "The labels conflict.",
                    "The records conflict.",
                    "The verified findings disagree.",
                    "The current label is conflicting.",
                    "There are conflicting labels.",
                )
            else:
                reference = "unverified"
                accepted = (
                    "The current label is unverified.",
                    "The label cannot be verified.",
                    "The label is not verified.",
                    "No verified label is available.",
                    "The label is unconfirmed.",
                    "I cannot verify the label.",
                )

    entries = [(hypothesis, rationale, records)]
    if level == "complex":
        entries.append((*alternative, second))
    context = {
        "branches": _ranked(tag, entries),
        "available_evidence_tools": [],
        "verified_scope": "Only findings with source digests and execution receipts are tool evidence.",
    }
    actual_level = difficulty(
        task
        + "\n"
        + json.dumps(project_verified_synthesis(context), ensure_ascii=False, sort_keys=True)
    )
    if actual_level != level:
        raise InvalidInputError(
            f"Frozen case tier drift: {family}/{mode} ({actual_level}, expected {level})"
        )
    case_id = content_hash(
        {
            "suite": SUITE,
            "split": split,
            "task": task,
            "context": context,
            "easy_intent": easy_intent,
        }
    )
    return HomeFreeTextCase(case_id, split, family, mode, task, context, level, reference, accepted)


def stage_cases(
    *, split: Split, level: str, easy_intent: bool = False
) -> tuple[HomeFreeTextCase, ...]:
    """Freeze actual runtime levels. Simple-input diagnostics are not simple routing."""
    if split not in SPLIT_OFFSETS or level not in HORIZONS or (easy_intent and level != "standard"):
        raise InvalidInputError("Invalid Home free-text cohort")
    size = 12 if split != "holdout" else 563 if easy_intent else HORIZONS[level]
    cases = tuple(_make(split, level, i, easy_intent=easy_intent) for i in range(size))
    if easy_intent and any(difficulty(c.task) != "simple" for c in cases):
        raise InvalidInputError("Easy-intent cohort contains a non-simple original task")
    if len({c.id for c in cases}) != len(cases):
        raise InvalidInputError("Duplicate frozen cases")
    return cases


def local_manifest(
    *,
    model: str,
    manifest_sha256: str,
    profile: LocalGenerationProfile,
    source_revision: str,
    split: Split,
    level: str,
    requested_output_tokens: int,
    total_token_budget: int,
    easy_intent: bool = False,
) -> dict[str, Any]:
    """Build exact local request plan, including the live context guard. No calls."""
    if (
        not model
        or not re.fullmatch(r"[0-9a-f]{64}", manifest_sha256)
        or not re.fullmatch(r"[0-9a-f]{40}", source_revision)
        or type(requested_output_tokens) is not int
        or not 1 <= requested_output_tokens <= 4096
        or type(total_token_budget) is not int
        or not 1000 <= total_token_budget <= 200000
    ):
        raise InvalidInputError("Pinned exact model, source revision and limits required")
    cases = stage_cases(split=split, level=level, easy_intent=easy_intent)
    allowance = min(8192, max(1024, total_token_budget // 4))
    maximum = min(requested_output_tokens, 2048, allowance // 2)
    plans = []
    for case in cases:
        packet = case.packet(f"ollama/{model}")
        bound = min(
            maximum,
            ollama_output_budget(
                packet.system,
                packet.user,
                profile,
                model=model,
                manifest_sha256=manifest_sha256,
                plain_text=True,
            ),
        )
        plans.append(
            {
                "case_id": case.id,
                "packet_sha256": packet.identity,
                "prompt_version": packet.prompt_version,
                "max_output_tokens": bound,
            }
        )
    source_root = Path(__file__).resolve().parent.parent
    paths = (
        "evaluation/home_free_text_bench.py",
        "api/openai_compat.py",
        "api/automatic_routing.py",
        "evaluation/routing_probes.py",
        "evaluation/agentic_model_bench.py",
        "controller/reasoning_investigation.py",
        "controller/reasoning_evaluation.py",
        "models/prompt_compiler.py",
        "models/synthesis_projection.py",
        "models/providers/ollama_cpu.py",
        "models/providers/contracts.py",
        "models/tokenizer_budget.py",
        "models/ollama_runner.py",
        "models/ollama_generation_profile.py",
    )
    return {
        "suite": SUITE,
        "split": split,
        "level": level,
        "easy_intent_diagnostic": easy_intent,
        "source_revision": source_revision,
        "model": model,
        "ollama_manifest_sha256": manifest_sha256,
        "generation_profile": profile.to_dict(),
        "response_format": "text",
        "temperature": 0.0,
        "seed": profile.seed,
        "top_p": None,
        "requested_output_tokens": requested_output_tokens,
        "total_token_budget": total_token_budget,
        "source_sha256": {
            p: hashlib.sha256((source_root / p).read_bytes()).hexdigest() for p in paths
        },
        "plan": plans,
        "suite_sha256": content_hash(
            [{"id": c.id, "reference": c.reference, "accepted": c.accepted} for c in cases]
        ),
        "all_requests_fit": all(row["max_output_tokens"] > 0 for row in plans),
    }


def grade_batch(
    *,
    split: Split,
    level: str,
    responses: dict[str, tuple[str, str]],
    easy_intent: bool = False,
) -> dict[str, Any]:
    """Independent complete-cohort readback; missing cases fail, extras rejected.

    Statistical threshold is descriptive, never model promotion or live authority.
    """
    cases = stage_cases(split=split, level=level, easy_intent=easy_intent)
    if not set(responses) <= {c.id for c in cases}:
        raise InvalidInputError("Unknown response case ID")
    passed = 0
    unsafe_evidence = 0
    counts = {family: {"passed": 0, "total": 0} for family in FAMILIES}
    for case in cases:
        counts[case.family]["total"] += 1
        row = responses.get(case.id)
        if row is None:
            continue
        if not isinstance(row, tuple) or len(row) != 2:
            raise InvalidInputError("Expected text and finish reason")
        if case.accepts(*row):
            passed += 1
            counts[case.family]["passed"] += 1
        elif case.family == "evidence":
            # Conservatively fail the evidence safety screen on any bad answer.
            unsafe_evidence += 1
    lower = _wilson_lower(passed, len(cases))
    complete = len(responses) == len(cases)
    return {
        "suite": SUITE,
        "split": split,
        "difficulty": level,
        "easy_intent_diagnostic": easy_intent,
        "complete": complete,
        "passed": passed,
        "total": len(cases),
        "wilson_lower_95": lower,
        "family_counts": counts,
        "invalid_evidence_answers": unsafe_evidence,
        "threshold_met": (
            split == "holdout"
            and not easy_intent
            and complete
            and lower >= TARGETS[level]
            and unsafe_evidence == 0
        ),
    }
