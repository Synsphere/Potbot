"""Paired, local Home coding jobs. Reports and route decisions are advisory only."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any
from uuid import UUID, uuid5

from potbot.controller.coding_recovery import passed_all
from potbot.controller.home_coding import HomeCoding
from potbot.domain.auth import WorkspaceContext
from potbot.domain.coding_actions import MAX_TURNS, PROFILE, TOOLS_SHA
from potbot.domain.coding_trial import Arm
from potbot.domain.errors import StateMismatchError
from potbot.domain.model_routing import RoutingStage, routing_transition
from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_ollama_measurements import (
    OllamaDeploymentSample,
    deployment_sample_statistics,
)
from potbot.evaluation.agentic_ollama_process import process_memory_profile
from potbot.evaluation.paired_confidence import exact_discordance_interval_95

Row = dict[str, Any]
METRICS = (
    "input_tokens",
    "output_tokens",
    "inference_ms",
    "money_microunits",
    "ram_peak",
    "vram_peak",
)


RESOURCES = (*METRICS, "elapsed_ms")


def require(ok: bool) -> None:
    if not ok:
        raise StateMismatchError("Incomplete or stale coding comparison evidence")


@dataclass(frozen=True)
class Case:
    # Commit only to the public task. Hidden tests remain with the independent grader.
    task: str
    source: str
    protected: bool

    @classmethod
    def freeze(cls, request: Row, *, protected: bool) -> Case:
        require(
            set(request)
            == {"repository", "tracked", "revision", "digest", "checks", "goal", "acceptance"}
        )
        require(all(request[k].strip() == request[k] for k in ("goal", "acceptance")))
        return cls(content_hash(request), request["digest"], protected)


def arm_identity(arm: Arm) -> Row:
    """Keep established run IDs for trials without process observation."""
    require(type(arm.measure_process_memory) is bool)
    fields = asdict(arm)
    if not fields.pop("measure_process_memory"):
        return fields
    return {**fields, "measure_process_memory": process_memory_profile()}


@dataclass(frozen=True)
class Plan:
    baseline: Arm
    candidate: Arm
    cases: tuple[Case, ...]
    policy: str
    grader: str
    workspace: UUID
    principal: UUID
    max_increase: tuple[tuple[str, int], ...] = ()

    def fingerprint(self) -> str:
        require(
            self.baseline != self.candidate
            and self.baseline.measure_process_memory is self.candidate.measure_process_memory
            and bool(self.grader)
            and type(self.cases) is tuple
            and 1 <= len(self.cases) <= 128
            and all(type(c.protected) is bool for c in self.cases)
            and len({c.source for c in self.cases})
            == len({c.task for c in self.cases})
            == len(self.cases)
        )
        limits = self.resource_limits()
        return content_hash(
            [
                arm_identity(self.baseline),
                arm_identity(self.candidate),
                [asdict(c) for c in self.cases],
                self.policy,
                self.grader,
                str(self.workspace),
                str(self.principal),
                PROFILE,
                TOOLS_SHA,
                MAX_TURNS,
            ]
            + ([{"max_increase": limits}] if limits else [])
        )

    def resource_limits(self) -> dict[str, int]:
        """Allowed candidate increases per case, in each metric's native units."""
        require(type(self.max_increase) is tuple)
        limits: dict[str, int] = {}
        for entry in self.max_increase:
            require(type(entry) is tuple and len(entry) == 2)
            name, value = entry
            require(
                type(name) is str
                and name in RESOURCES
                and name not in limits
                and measure(value) is not None
            )
            limits[name] = value
        return dict(sorted(limits.items()))

    def run_id(self, case: Case, arm: Arm) -> UUID:
        require(case in self.cases and arm in (self.baseline, self.candidate))
        return uuid5(
            self.workspace, content_hash([self.fingerprint(), case.task, arm_identity(arm)])
        )

    def check(self, home: HomeCoding, context: WorkspaceContext) -> None:
        require(
            context.workspace_id == self.workspace
            and context.principal_id == self.principal
            and home.policy.fingerprint == self.policy
        )
        for arm in (self.baseline, self.candidate):
            require(
                home.policy.rule("ollama", arm.model, "coding").ollama_manifest_sha256 == arm.pin
            )

    def submit(
        self,
        home: HomeCoding,
        context: WorkspaceContext,
        case: Case,
        request: Row,
        arm: Arm,
        *,
        release: Callable[[str], bool] | None = None,
    ) -> UUID:
        """Submit one admitted job at a time. Repeating a submission uses Home's run key."""
        self.check(home, context)
        require(Case.freeze(request, protected=case.protected) == case)
        run = self.run_id(case, arm)
        if case.protected:
            require(release is not None and release(self.fingerprint()) is True)
        home.start(context, dict(request, run=str(run), model=arm.model), trial=arm)
        return run


@dataclass(frozen=True)
class Verdict:
    grader: str
    task: str
    patch: str
    passed: bool
    review_sha256: str | None = None
    plan_sha256: str | None = None


@dataclass(frozen=True)
class Peaks:
    """Independent peak byte readings tied to one model turn."""

    turn_key: str
    ram: int | None
    vram: int | None


MemoryReader = Callable[[str, int, str, str], Peaks | None]


def measure(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def checked_deployment(
    run: str, turn: int, usage: Row, *, measure_process_memory: bool
) -> Row | None:
    if not {"deployment", "preloaded", "deployment_sha256"}.intersection(usage):
        return None
    recorded = usage.copy()
    receipt = recorded.pop("deployment_sha256", None)
    require(receipt == content_hash([run, turn, recorded]) and type(usage.get("preloaded")) is bool)
    sample = OllamaDeploymentSample.from_dict(usage.get("deployment"))
    require(
        sample.manifest_revision == "sha256:" + usage["manifest"]
        and sample.loaded_model_vram_bytes == 0
        and (sample.process_memory is None or measure_process_memory)
        and usage["reason"] in ("stop", "length")
    )
    return sample.to_dict()


def deployment_summary(turns: list[Row]) -> Row:
    groups: dict[tuple[str, bool], list[OllamaDeploymentSample]] = {}
    for turn in turns:
        if turn["deployment"] is not None:
            group = (turn["step"], turn["preloaded"])
            groups.setdefault(group, []).append(
                OllamaDeploymentSample.from_dict(turn["deployment"])
            )
    return dict(
        turns=len(turns),
        missing=sum(t["deployment"] is None for t in turns),
        groups=[
            dict(step=step, preloaded=loaded, statistics=deployment_sample_statistics(samples))
            for (step, loaded), samples in sorted(groups.items())
        ],
    )


def observe(
    plan: Plan,
    case: Case,
    arm: Arm,
    row: Row,
    grade: Callable[[str, str], Verdict],
    memory: MemoryReader | None = None,
) -> Row:
    run = str(plan.run_id(case, arm))
    b = row["binding"]
    request = {
        k: b[k]
        for k in ("repository", "tracked", "revision", "digest", "checks", "goal", "acceptance")
    }
    profile = arm.packet(b["checks"])
    require(
        row["id"] == run
        and Case.freeze(request, protected=case.protected) == case
        and b["workspace"] == str(plan.workspace)
        and b["model"] == arm.model
        and b["pin"] == arm.pin
        and b["tools"] == TOOLS_SHA
        and b["profile"] == PROFILE
        and b["trial"] == profile
    )
    result = row["result"]
    turns = []
    for i, u in enumerate(result.get("usage", [])):
        step = "initial" if i == 0 else "followup"
        require(
            u["step"] == step
            and u["variant"] == content_hash(profile[step])
            and u["model"] == arm.model
            and u["manifest"] == arm.pin
            and u["tools"] == TOOLS_SHA
            and u["profile"] == PROFILE
        )
        deployment = checked_deployment(
            run, i + 1, u, measure_process_memory=arm.measure_process_memory
        )
        if memory is not None:
            key = (run, i + 1, arm.pin, u["prompt"])
            sample = memory(*key)
            if sample is not None:
                require(sample.turn_key == content_hash(key))
                u = u.copy()
                for name, reading in (("ram_peak", sample.ram), ("vram_peak", sample.vram)):
                    if reading is not None:
                        require(u.get(name) is None or u[name] == reading)
                        u[name] = reading
        turns.append(
            dict(
                step=step,
                variant=u["variant"],
                deployment=deployment,
                deployment_sha256=u.get("deployment_sha256"),
                preloaded=u.get("preloaded"),
                prompt=u["prompt"],
                reason=u["reason"],
                **{k: measure(u.get(k)) for k in METRICS},
            )
        )
    # HostedJobRunner marks a normal turn-limit stop as a failed job. A
    # completed negative example still has measured costs. Other failures,
    # interruptions and unsettled operations cannot supply paired evidence.
    terminal = (row["jobState"], row["stage"], row["error"])
    completed = (
        terminal
        in (
            ("succeeded", "review", None),
            ("failed", "exhausted", "budget_exhausted"),
        )
        and result.get("pending") is None
    )
    if completed:
        require(type(result["turn"]) is int and 0 < len(turns) == result["turn"] <= MAX_TURNS)
    outcome = "incomplete"
    patch = None
    review = None
    if completed and row["stage"] == "exhausted":
        require(len(turns) == MAX_TURNS)
        outcome = "exhausted"
    if completed and row["stage"] == "review":
        diff = result["diff"]
        require(bool(diff.strip()) and passed_all(result["reports"], b["checks"]))
        patch = content_hash(diff)
        verdict = grade(case.task, diff)
        require(
            verdict.grader == plan.grader
            and verdict.task == case.task
            and verdict.patch == patch
            and type(verdict.passed) is bool
            and (
                (verdict.review_sha256 is None and verdict.plan_sha256 is None)
                or (verdict.review_sha256 is not None and verdict.plan_sha256 == plan.fingerprint())
            )
        )
        review = verdict.review_sha256
        outcome = "verified" if verdict.passed else "rejected"
    missing = [k for k in METRICS if not completed or not turns or any(t[k] is None for t in turns)]
    if not turns or any(t["deployment"] is None or None in t["deployment"].values() for t in turns):
        missing.append("deployment")
    if arm.measure_process_memory and (
        not turns
        or any(t["deployment"] is None or "process_memory" not in t["deployment"] for t in turns)
    ):
        missing.append("process_memory")
    elapsed = measure(result.get("elapsed_ms"))
    if elapsed is None or not completed:
        missing.append("elapsed_ms")
    return dict(
        run=run,
        job=row["job"],
        stage=row["stage"],
        state=row["jobState"],
        error=row["error"],
        outcome=outcome,
        patch=patch,
        review_sha256=review,
        turns=turns,
        elapsed_ms=elapsed,
        missing=missing,
    )


def resource_value(run: Row, name: str) -> int | None:
    if name in run["missing"]:
        return None
    if name == "elapsed_ms":
        return measure(run[name])
    values: list[int] = []
    for turn in run["turns"]:
        value = measure(turn[name])
        if value is None:
            return None
        values.append(value)
    if not values:
        return None
    return max(values) if name.endswith("_peak") else sum(values)


def paired_resources(left: Row, right: Row, limits: dict[str, int]) -> Row:
    """Compare whole jobs, keeping unknowns distinct from measured ties."""
    differences: Row = {}
    exceeded = []
    for name in RESOURCES:
        before = resource_value(left, name)
        after = resource_value(right, name)
        delta = None if before is None or after is None else after - before
        differences[name] = delta
        if name in limits and delta is not None and delta > limits[name]:
            exceeded.append(name)
    return dict(delta=differences, exceeded=exceeded)


def compare(
    plan: Plan,
    home: HomeCoding,
    context: WorkspaceContext,
    grade: Callable[[str, str], Verdict],
    memory: MemoryReader | None = None,
) -> Row:
    plan.check(home, context)
    limits = plan.resource_limits()
    pairs: list[Row] = []
    wins = losses = 0
    eligible = True
    for case in plan.cases:
        left, right = (
            observe(plan, case, arm, home.inspect(context, plan.run_id(case, arm)), grade, memory)
            for arm in (plan.baseline, plan.candidate)
        )
        delta = int(right["outcome"] == "verified") - int(left["outcome"] == "verified")
        resources = paired_resources(left, right, limits)
        pairs.append(
            dict(
                task=case.task,
                protected=case.protected,
                baseline=left,
                candidate=right,
                delta=delta,
                resources=resources,
            )
        )
        if case.protected and "incomplete" not in (left["outcome"], right["outcome"]):
            wins += int(delta > 0)
            losses += int(delta < 0)
        if (
            right["outcome"] != "verified"
            or left["outcome"] == "incomplete"
            or resources["exceeded"]
            or left["missing"]
            or right["missing"]
        ):
            eligible = False
    n = sum(c.protected for c in plan.cases)
    complete = all(
        p[label]["outcome"] != "incomplete"
        for p in pairs
        if p["protected"]
        for label in ("baseline", "candidate")
    )
    interval = exact_discordance_interval_95(wins, losses, n) if n and complete else None
    totals: dict[str, Row] = {}
    for label in ("baseline", "candidate"):
        runs = [pair[label] for pair in pairs]
        turns = [t for run in runs for t in run["turns"]]
        totals[label] = {"deployment": deployment_summary(turns)}
        for name in RESOURCES:
            values = [resource_value(run, name) for run in runs]
            aggregate = max if name.endswith("_peak") else sum
            totals[label][name] = (
                None if None in values else aggregate([v for v in values if v is not None])
            )
    return dict(
        max_increase=limits,
        totals=totals,
        plan=plan.fingerprint(),
        pairs=pairs,
        protected=n,
        wins=wins,
        losses=losses,
        interval95=interval,
        eligible=bool(eligible and interval and interval[0] > 0 and not losses),
    )


@dataclass(frozen=True)
class Recommendation:
    plan: str
    stage: RoutingStage = RoutingStage.DRAFT
    evidence: str = ""

    def transition(
        self,
        plan: Plan,
        requested: RoutingStage,
        *,
        current: Arm,
        home: HomeCoding,
        context: WorkspaceContext,
        grade: Callable[[str, str], Verdict],
        approve: Callable[[str], bool],
        release: Callable[[str], bool] | None = None,
        memory: MemoryReader | None = None,
    ) -> Recommendation:
        """Project a reviewed change. The durable routing owner still controls activation."""
        stage = routing_transition(self.stage, requested)
        require(self.plan == plan.fingerprint() and current == self.preferred(plan))
        if stage == RoutingStage.ROLLED_BACK:
            return Recommendation(self.plan, stage, self.evidence)
        require(release is not None and release(self.plan) is True)
        report = compare(plan, home, context, grade, memory)
        digest = content_hash(report)
        require(
            stage in (RoutingStage.SHADOW, RoutingStage.CANARY, RoutingStage.PROMOTED)
            and report["plan"] == self.plan
            and report["eligible"] is True
            and (
                self.stage in (RoutingStage.DRAFT, RoutingStage.ROLLED_BACK)
                or self.evidence == digest
            )
            and approve(
                content_hash([asdict(self) | {"stage": self.stage.value}, stage.value, digest])
            )
            is True
        )
        return Recommendation(self.plan, stage, digest)

    def preferred(self, plan: Plan) -> Arm:
        require(self.plan == plan.fingerprint())
        return plan.candidate if self.stage == RoutingStage.PROMOTED else plan.baseline
