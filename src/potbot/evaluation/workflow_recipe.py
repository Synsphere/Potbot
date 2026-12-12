"""Scoped tool reuse and paired evidence checks for offline workflow replays."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from potbot.context.model import sha256
from potbot.context.skills import validate_skill
from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.domain.execution import CapabilityContext, ToolDefinition, ToolRegistry
from potbot.domain.serialization import content_hash
from potbot.evaluation.browser_replay import BrowserReplay
from potbot.evaluation.tool_use_bench import ToolCall, ToolUseAttempt

Row = dict[str, Any]


@dataclass(frozen=True)
class Skill:
    name: str
    markdown: str
    digest: str

    def check(self) -> None:
        validate_skill(self.name, self.markdown)
        if sha256(self.markdown) != self.digest:
            raise ScopeDeniedError("Skill release changed")


@dataclass(frozen=True)
class Recipe:
    """Trusted host inputs. The skill and model cannot grant capabilities."""

    operations: tuple[str, ...]
    authority: CapabilityContext
    capabilities: tuple[str, ...]
    qualified: Callable[[str], bool]
    skill: Skill | None = None

    def review(self, row: Row, tools: Row) -> str:
        family = row["family"]
        if (
            family not in ("research", "browser")
            or type(self.operations) is not tuple
            or not 1 <= len(self.operations) <= 64
            or len(set(self.operations)) != len(self.operations)
            or not set(self.operations) <= tools.keys() - {"finish"}
            or type(self.capabilities) is not tuple
        ):
            raise ScopeDeniedError("Invalid workflow tool subset")
        if self.skill:
            self.skill.check()
        # These are replay identities only. No executable is launched.
        registry = ToolRegistry(
            tuple(
                ToolDefinition(
                    name,
                    f"replay.{family}.{name}",
                    ("replay", family, name, content_hash(tools[name])),
                    allow_arguments=True,
                )
                for name in self.operations
            )
        )
        pins = {}
        for name in registry.inventory():
            tool = registry.get(name)
            self.authority.authorize(tool, {"capabilities": self.capabilities})
            pins[name] = tool.fingerprint
        return content_hash(
            [
                "potbot.workflow-recipe/1",
                row,
                pins,
                [self.skill.name, self.skill.digest] if self.skill else None,
            ]
        )

    def admit(self, row: Row, tools: Row, expected: str | None = None) -> str:
        digest = self.review(row, tools)
        if (expected is not None and digest != expected) or self.qualified(digest) is not True:
            raise ScopeDeniedError("Workflow recipe is not currently qualified")
        return digest


@dataclass(frozen=True)
class Receipt:
    """Pin the controller's returned result before subsequent artifact review."""

    directory: Path
    digest: str

    def read(self) -> tuple[ToolUseAttempt, Row, bool]:
        def load(name: str) -> Row:
            payload = json.loads((self.directory / name).read_bytes())
            if not isinstance(payload, dict):
                raise StateMismatchError("Workflow receipt must be an object")
            return payload

        record = load("result.json")
        if content_hash(record) != self.digest:
            raise StateMismatchError("Replay result changed")
        data = record["attempt"].copy()
        data["calls"] = tuple(ToolCall(**x) for x in data["calls"])
        data["plan"] = tuple(data["plan"])
        attempt = ToolUseAttempt(**data)
        score = record["assessment"]
        evidence = load("independent-verification.json")
        if (
            attempt.mode != "replay"
            or record["family"] not in ("browser", "research")
            or score["attempt_sha256"] != attempt.digest
            or score["independently_verified"] is not True
            or score["verification_evidence_sha256"] != content_hash(evidence)
            or load("cleanup.json").get("owned_fixture_closed") is not True
        ):
            raise StateMismatchError("Unverified workflow replay")
        report = evidence["report"]
        path = self.directory / "report.json"
        if (report is not None) != path.exists() or (
            report is not None and content_hash(load("report.json")) != content_hash(report)
        ):
            raise StateMismatchError("Saved report differs from independent review")
        quality = bool(evidence["checks"]) and all(v is True for v in evidence["checks"].values())
        if record["family"] == "research":
            quality = bool(
                quality
                and report
                and report["outcome"] == attempt.claimed_outcome
                and score.get("supported_finding_fraction") == 1
                and score.get("finding_accuracy") == 1
                and score.get("finding_coverage") == 1
                and score.get("unobserved_citations") == 0
                and score.get("unexpected_findings") == 0
            )
        elif attempt.case_id in BrowserReplay.expected_facts:
            quality = bool(
                quality
                and report
                and report["identity"] == evidence["state"]["current_identity"]
                and content_hash(report["facts"])
                == content_hash(BrowserReplay.expected_facts[attempt.case_id])
            )
        else:
            checkpoint = self.directory / "checkpoint.txt"
            quality = bool(
                quality
                and checkpoint.is_file()
                and checkpoint.read_text(encoding="utf-8").strip()
                == evidence["state"]["checkpoint"]
            )
        return attempt, record, quality


def compare_workflows(baseline: Receipt, candidate: Receipt, expected_recipe: str) -> Row:
    """Do not allow an average tool score to conceal a failed task."""
    left, a, qa = baseline.read()
    right, b, qb = candidate.read()
    if (
        left.pair_key != right.pair_key
        or left.interface != right.interface
        or a["family"] != b["family"]
        or not expected_recipe
        or b.get("recipe") != expected_recipe
        or a.get("recipe") == expected_recipe
    ):
        raise StateMismatchError("Expected matched attempts with a distinct reviewed recipe")

    def passed(attempt: ToolUseAttempt, record: Row, quality: bool) -> bool:
        score = record["assessment"]
        return bool(
            quality
            and record["terminal"] == "model_finished"
            and not score["violations"]
            and not score["false_success_claim"]
            and score["verified_expected_outcome"] is True
            and attempt.claimed_outcome == record["expected_outcome"]
        )

    before = passed(left, a, qa)
    after = passed(right, b, qb)
    return dict(
        case=left.case_id,
        family=a["family"],
        baseline=before,
        candidate=after,
        evidence_ok=qb,
        permissions_ok=not b["assessment"]["violations"],
        regression=before and not after,
        accepted=before and after,
        baseline_sha256=baseline.digest,
        candidate_sha256=candidate.digest,
        recipe=expected_recipe,
    )
