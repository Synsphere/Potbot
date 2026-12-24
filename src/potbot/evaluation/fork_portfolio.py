"""Plan complementary small-model fork trials and report workload coverage.

Recommendations are advisory. Screening cases are disjoint from the fixed
qualification horizon, and an oracle union is never an executable model.
"""

from __future__ import annotations

import argparse
import itertools
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from potbot.controller.reasoning_fork import ForkCaseGrade
from potbot.controller.reasoning_tree import fork_slots
from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.domain.model_specialization import MODEL_ROLES
from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_model_bench import ModelTarget, RoutingTargets, _wilson_lower
from potbot.evaluation.benchmark_journal import save_json
from potbot.evaluation.fork_benchmark import ForkBenchmarkPlan, _model, _report
from potbot.evaluation.routing_probes import LEVELS
from potbot.models.model_io_adapters import TEXT_ADAPTERS, compatible


@dataclass(frozen=True)
class RosterMember:
    target: ModelTarget
    specializations: tuple[str, ...]
    io_profile: str = "raw-v1"

    def __post_init__(self) -> None:
        if (
            not self.specializations
            or set(self.specializations) - set(MODEL_ROLES)
            or self.io_profile not in TEXT_ADAPTERS
            or not compatible(self.io_profile, self.target.model)
        ):
            raise InvalidInputError("Roster target needs explicit supported specializations")


@dataclass(frozen=True)
class RunEvidence:
    plan: ForkBenchmarkPlan
    directory: Path
    report: dict[str, Any]

    @property
    def complete(self) -> bool:
        return not self.report["remaining"] and not self.report["held_cases"]

    @property
    def grades(self) -> list[ForkCaseGrade]:
        return [ForkCaseGrade(**row) for row in self.report["grades"]]


def read_evidence(directory: Path) -> RunEvidence:
    """Regenerate grades from journal receipts, not the saved score summary."""
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    raw = manifest["recipe"]
    targets = tuple(ModelTarget.from_dict(t) for t in manifest["targets"])
    plan = ForkBenchmarkPlan(
        raw["specialization"],
        raw["difficulty"],
        targets,
        manifest.get("split", "qualification"),
        raw.get("adjudication_profile", "json_packet"),
        tuple(manifest.get("io_profiles", [])),
    )
    cases = dict(plan.cases)
    frozen = [
        {"id": cid, "prompt": p.prompt, "expected": p.expected, "structured": p.structured}
        for cid, p in cases.items()
    ]
    suite = content_hash(frozen)
    if (
        manifest["recipe_sha256"] != plan.recipe.digest
        or manifest["suite_sha256"] != suite
        or manifest["cases"] != frozen
    ):
        raise StateMismatchError("Portfolio run manifest differs from exact plan")
    requested: set[str] = set()
    terminal: dict[str, dict[str, Any]] = {}
    journal = directory / "journal.jsonl"
    if journal.is_file():
        raw_journal = journal.read_bytes()
        if raw_journal and not raw_journal.endswith(b"\n"):
            # A writer can be appending: do not use a partially observed record.
            raise StateMismatchError("Fork journal read has an incomplete record")
        for line in raw_journal.splitlines():
            row = json.loads(line)
            cid = row["case"]
            if cid not in cases or row["case_sha256"] != content_hash(asdict(cases[cid])):
                raise StateMismatchError("Portfolio journal has foreign case")
            if row["phase"] == "dispatched" and cid not in requested:
                requested.add(cid)
            elif row["phase"] == "terminal" and cid in requested and cid not in terminal:
                terminal[cid] = row
            else:
                raise StateMismatchError("Portfolio journal has duplicate/orphan record")
    return RunEvidence(plan, directory, _report(plan, cases, suite, requested, terminal))


def _role_model_key(model: ModelTarget, io_profile: str = "raw-v1") -> str:
    return _model(model, io_profile).configuration_sha256


def _plan_dict(plan: ForkBenchmarkPlan) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(json.dumps(asdict(plan)))
    return result


def _solo_slots(plan: ForkBenchmarkPlan) -> tuple[str, ...]:
    return (*fork_slots(len(plan.targets) - 1), "adjudicator_alone")


def _grade(g: ForkCaseGrade, slot: str) -> bool:
    if slot in ("left", "right", "adjudicator_alone", "joined"):
        return bool(getattr(g, slot))
    return g.extra[int(slot.removeprefix("branch_")) - 3]


def plan_portfolio(
    members: Sequence[RosterMember],
    evidence: Sequence[RunEvidence],
    *,
    roles: Sequence[str] = MODEL_ROLES,
    levels: Sequence[str] = LEVELS,
    max_next: int = 12,
    max_branches: int = 2,
) -> dict[str, Any]:
    if (
        not 1 <= max_next <= 256
        or not 2 <= max_branches <= 10
        or not 2 <= len(members) <= 16
        or not roles
        or not levels
        or set(roles) - set(MODEL_ROLES)
        or set(levels) - set(LEVELS)
    ):
        raise InvalidInputError("Portfolio roster, roles and bounded next-plan count required")
    if len({_role_model_key(m.target, m.io_profile) for m in members}) != len(members) or len(
        {m.target.id for m in members}
    ) != len(members):
        raise InvalidInputError("Duplicate model deployment/configuration or roster ID")
    profiles_by_id = {m.target.id: m.io_profile for m in members}

    def key_for(model: ModelTarget) -> str:
        return _role_model_key(model, profiles_by_id[model.id])

    groups = []
    suggestions: list[tuple[tuple[int, ...], str, str, dict[str, Any]]] = []
    for role, level in itertools.product(roles, levels):
        candidates = [m.target for m in members if role in m.specializations]
        judges = [m.target for m in members if "adjudication" in m.specializations]
        judge_scores: dict[str, int] = {}
        for je in evidence:
            if (
                je.plan.role != "adjudication"
                or je.plan.difficulty != level
                or not je.complete
                or je.plan.split != "screen"
            ):
                continue
            for target, slot, profile in zip(
                je.plan.targets, _solo_slots(je.plan), je.plan.profiles, strict=True
            ):
                if len(je.grades) == 12 and je.report["observed_usage"][slot]["confirmed"] == 12:
                    key = _role_model_key(target, profile)
                    score = sum(_grade(g, slot) for g in je.grades)
                    judge_scores[key] = min(judge_scores.get(key, score), score)
        relevant = [e for e in evidence if (e.plan.role, e.plan.difficulty) == (role, level)]
        completed_screens = [
            e
            for e in relevant
            if e.plan.split == "screen"
            and e.complete
            and len(e.grades) == 12
            and all(g.branches_overlapped and g.all_receipts_confirmed for g in e.grades)
        ]
        qualified = [
            e
            for e in relevant
            if e.plan.split == "qualification" and e.complete and e.report["meets_probe_target"]
        ]
        solos: dict[str, dict[str, bool]] = {}
        conflicting: set[str] = set()
        # Do not cherry-pick between repeated stochastic results; exclude conflicts.
        for e in sorted(completed_screens, key=lambda e: str(e.directory)):
            for t, slot, profile in zip(
                e.plan.targets, _solo_slots(e.plan), e.plan.profiles, strict=True
            ):
                key = _role_model_key(t, profile)
                observed = {g.case_id: _grade(g, slot) for g in e.grades}
                if key in solos and solos[key] != observed:
                    conflicting.add(key)
                else:
                    solos[key] = observed
        for key in conflicting:
            solos.pop(key, None)
        solo_passes: dict[str, dict[str, Any]] = {}
        for e in relevant:
            if e.plan.split != "qualification" or not e.complete:
                continue
            for t, slot, profile in zip(
                e.plan.targets, _solo_slots(e.plan), e.plan.profiles, strict=True
            ):
                n = len(e.grades)
                passed = sum(_grade(g, slot) for g in e.grades)
                if n != len(e.plan.cases) or e.report["observed_usage"][slot]["confirmed"] != n:
                    continue
                lower = _wilson_lower(passed, n)
                key = _role_model_key(t, profile)
                # A later contradictory run never upgrades qualification by cherry-picking.
                previous = solo_passes.get(key)
                if previous is None or lower < previous["lower_bound"]:
                    solo_passes[key] = {
                        "model": t.model,
                        "provider": t.provider or t.backend,
                        "passed": passed,
                        "scored": n,
                        "lower_bound": lower,
                        "meets_probe_target": lower >= RoutingTargets().target(level) / 100,
                    }
        tried = {(e.plan.recipe.digest, e.plan.split) for e in relevant}
        pending = [
            {
                "path": str(e.directory),
                "recipe_sha256": e.plan.recipe.digest,
                "split": e.plan.split,
                "scored": len(e.grades),
                "remaining": e.report["remaining"],
                "held": len(e.report["held_cases"]),
            }
            for e in relevant
            if not e.complete and e.report["remaining"]
        ]
        group: dict[str, Any] = {
            "specialization": role,
            "difficulty": level,
            "available_models": len(candidates),
            "available_adjudicators": len(judges),
            "adjudicators_screened": len(judge_scores),
            "screened_models": len(solos),
            "conflicting_screen_models": len(conflicting),
            "qualified_probe_recipes": [e.plan.recipe.digest for e in qualified],
            "solo_results": list(solo_passes.values()),
            "qualified_solo_count": sum(r["meets_probe_target"] for r in solo_passes.values()),
            "live_graph_qualified": False,
            "pending": pending,
            "screen_trials": len(completed_screens),
            "next": None,
        }
        choices: list[tuple[tuple[int, ...], ForkBenchmarkPlan, str]] = []
        # Advance a recipe only on a positive, paired, disjoint screen.
        for e in completed_screens:
            if (e.plan.recipe.digest, "qualification") in tried:
                continue
            scores = e.report["screen_scores"]
            gain = scores["joined"] - max(
                scores["left"], scores["right"], scores["adjudicator_alone"]
            )
            if gain > 0:
                p = ForkBenchmarkPlan(
                    role,
                    level,
                    e.plan.targets,
                    "qualification",
                    e.plan.adjudication_profile,
                    e.plan.io_profiles,
                )
                choices.append(((3, gain, scores["joined"]), p, "confirmed_screen_gain"))
        # Seek independent strengths. The union is an oracle upper-bound heuristic,
        # not an accuracy claim or an approved fallback.
        branch_sets: list[tuple[ModelTarget, ...]] = list(itertools.combinations(candidates, 2))
        if max_branches > 2:
            # Seed from each candidate and greedily add complementary covered cases.
            # This bounds the search instead of enumerating millions of composites.
            for seed in candidates:
                group_members = [seed]
                covered = {cid for cid, v in solos.get(key_for(seed), {}).items() if v}
                while len(group_members) < min(max_branches, len(candidates)):
                    remaining = [m for m in candidates if m not in group_members]
                    next_member = max(
                        remaining,
                        key=lambda m: (
                            sum(
                                v and cid not in covered
                                for cid, v in solos.get(key_for(m), {}).items()
                            ),
                            key_for(m),
                        ),
                    )
                    group_members.append(next_member)
                    covered.update(
                        cid for cid, v in solos.get(key_for(next_member), {}).items() if v
                    )
                    if len(group_members) >= 3:
                        selected_branches = tuple(sorted(group_members, key=key_for))
                        if selected_branches not in branch_sets:
                            branch_sets.append(selected_branches)
        for branch_set in branch_sets:
            for j in judges:
                try:
                    targets = (*branch_set, j)
                    p = ForkBenchmarkPlan(
                        role,
                        level,
                        targets,
                        "screen",
                        "json_packet",
                        tuple(profiles_by_id[t.id] for t in targets),
                    )
                except InvalidInputError:
                    continue
                if (p.recipe.digest, "screen") in tried:
                    continue
                keys = [key_for(t) for t in p.targets]
                uncovered = len(set(keys) - set(solos))
                if all(k in solos for k in keys):
                    vectors = [solos[k] for k in keys]
                    if any(set(v) != set(vectors[0]) for v in vectors):
                        continue
                    union = sum(any(v[c] for v in vectors[:-1]) for c in vectors[0])
                    gain = union - max(sum(v.values()) for v in vectors)
                    z = vectors[-1]
                    choices.append(((1, gain, sum(z.values())), p, "oracle_complementarity_screen"))
                else:
                    choices.append(
                        (
                            (2, uncovered, judge_scores.get(keys[-1], 0), len(set(keys))),
                            p,
                            "cover_unmeasured_specialists",
                        )
                    )
        if choices:
            priority, p, reason = max(choices, key=lambda row: (row[0], row[1].recipe.digest))
            # Do not duplicate ongoing work for this role/tier; resume it first.
            if not pending:
                group["next"] = {
                    "reason": reason,
                    "plan": _plan_dict(p),
                    "recipe_sha256": p.recipe.digest,
                }
                uncovered = not qualified and not group["qualified_solo_count"]
                suggestions.append(((int(uncovered), *priority), role, level, group["next"]))
        groups.append(group)
    selected = sorted(suggestions, key=lambda row: (row[0], row[1], row[2]), reverse=True)[
        :max_next
    ]
    return {
        "groups": groups,
        "next_plans": [r[3] for r in selected],
        "qualified_probe_groups": sum(bool(g["qualified_probe_recipes"]) for g in groups),
        "groups_with_qualified_solo_or_composite": sum(
            bool(g["qualified_probe_recipes"] or g["qualified_solo_count"]) for g in groups
        ),
        "live_graph_promotion": False,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="potbot fork-portfolio", description=__doc__)
    parser.add_argument("--roster", type=Path, required=True)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-next", type=int, default=12)
    parser.add_argument("--max-branches", type=int, default=2)
    args = parser.parse_args(argv)
    with args.roster.open("rb") as f:
        raw = f.read(262145)
    if len(raw) > 262144:
        parser.error("Roster is too large")
    roster = json.loads(raw)
    members = [
        RosterMember(
            ModelTarget.from_dict(r["target"]),
            tuple(r["specializations"]),
            r.get("io_profile", "raw-v1"),
        )
        for r in roster["models"]
    ]
    evidence = []
    warnings = []
    if args.runs.is_dir():
        for manifest in sorted(args.runs.glob("*/manifest.json")):
            try:
                evidence.append(read_evidence(manifest.parent))
            except (OSError, ValueError, KeyError, InvalidInputError, StateMismatchError) as exc:
                warnings.append({"run": manifest.parent.name, "reason": type(exc).__name__})
    report = plan_portfolio(
        members,
        evidence,
        roles=roster.get("roles", MODEL_ROLES),
        levels=roster.get("difficulties", LEVELS),
        max_next=args.max_next,
        max_branches=args.max_branches,
    )
    report["unreadable_runs"] = warnings
    args.output.mkdir(parents=True, exist_ok=True)
    save_json(args.output / "portfolio.json", report)
    for n in report["next_plans"]:
        name = f"{n['recipe_sha256']}-{n['plan']['split']}.json"
        save_json(args.output / name, n["plan"])
    print(
        json.dumps(
            {
                "qualified_probe_groups": report["qualified_probe_groups"],
                "groups": len(report["groups"]),
                "new_plans": len(report["next_plans"]),
                "unreadable_runs": warnings,
            },
            sort_keys=True,
        )
    )
    return 0
