"""One idle-time benchmark loop for a scoped Potbot service."""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from potbot.controller.reasoning_fork_registry import (
    LiveFork,
    fork_contract,
    matching_member,
    read_forks,
)
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.model_specialization import MODEL_ROLES, ModelRequirement
from potbot.domain.serialization import content_hash
from potbot.evaluation.routing_discovery import Discovery, benchmark_capacity
from potbot.evaluation.routing_evidence import (
    Candidate,
    Evidence,
    Score,
    Settings,
    ranked_choices,
)
from potbot.evaluation.routing_native_receipts import load_native_quality
from potbot.evaluation.routing_portable_receipts import (
    load_portable_quality,
    route_runtime_identity,
)
from potbot.evaluation.routing_probes import LEVELS, SUITE, difficulty, sample_size
from potbot.evaluation.routing_resources import ProbeDeferred
from potbot.models.hosted_catalog import HostedModelDirectory
from potbot.models.hosted_policy import HostedPolicy
from potbot.models.providers.contracts import model_name
from potbot.vibeflow import notify_event

if TYPE_CHECKING:
    from fastapi import FastAPI


def _eligible(score: Score) -> bool:
    return score.model.granted and score.status == "qualified"


_Preference = tuple[str, str]  # Exact Ollama tag and manifest SHA-256.


def read_simple_local_preferences(path: Path) -> dict[str, _Preference]:
    """Read optional ranking preferences, not provider authorization or evidence."""
    try:
        with path.open("rb") as stream:
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError
        data = json.loads(raw)
        if (
            type(data) is not dict
            or set(data) != {"schema_version", "branches"}
            or type(data["schema_version"]) is not int
            or data["schema_version"] != 1
        ):
            raise ValueError
        entries = data["branches"]
        if type(entries) is not dict or set(entries) - {"reasoning", "coding"}:
            raise ValueError
        result = {}
        for role, entry in entries.items():
            if type(entry) is not dict or set(entry) != {"model", "manifest_sha256"}:
                raise ValueError
            tag = model_name(entry["model"])
            digest = entry["manifest_sha256"]
            if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
                raise ValueError
            result[role] = (tag, digest)
        return result
    except FileNotFoundError:
        return {}
    except (OSError, InvalidInputError, TypeError, ValueError, RecursionError):
        raise InvalidInputError("Invalid simple-local-preference.json settings") from None


def _choices(scores: list[Score], preference: _Preference | None) -> list[tuple[Score, str]]:
    eligible = ranked_choices([score for score in scores if _eligible(score)])
    if preference:
        for i, (score, _) in enumerate(eligible):
            m = score.model
            if score.level == "simple" and m.local and (m.name, m.revision) == preference:
                eligible.pop(i)
                eligible.insert(0, (score, "operator_preferred"))
                break
    return eligible


def _branch(
    scores: list[Score], target: int, hold: str | None, preference: _Preference | None = None
) -> dict[str, Any]:
    """Explain the last scan without resolving credentials or probing a model."""
    choices = []
    excluded: dict[str, int] = {}
    for score in scores:
        if not _eligible(score):
            reason = (
                "grant_required"
                if not score.model.granted
                else score.benchmark_hold or score.status
            )
            excluded[reason] = excluded.get(reason, 0) + 1
    if not hold:
        for score, reason in _choices(scores, preference):
            choices.append(
                {
                    "provider": score.model.provider,
                    "model": score.model.name,
                    "reason": reason,
                    "passed": score.passed,
                    "completed": score.total,
                    **(
                        {"quality_evidence": score.portable_quality.view()}
                        if score.uses_portable and score.portable_quality is not None
                        else {}
                    ),
                }
            )
    if not hold and not choices:
        if not sample_size(target):
            hold = "unattainable_target"
        elif not scores:
            hold = "no_evidence"
        elif any(s.model.granted and s.status in ("pending", "retry") for s in scores):
            hold = "insufficient_evidence"
        else:
            hold = "no_eligible_model"
    return {
        "state": hold or "available",
        "target_percent": target,
        "required": sample_size(target),
        "preferred": choices[0] if choices else None,
        "fallbacks": choices[1:],
        "excluded": excluded,
        **(
            {
                "configured_preference": {
                    "provider": "ollama",
                    "model": preference[0],
                    "state": "eligible"
                    if choices and choices[0]["reason"] == "operator_preferred"
                    else "awaiting_qualified_deployment",
                }
            }
            if preference
            else {}
        ),
    }


class AutomaticRouting:
    """Background I/O is separate from read-only catalog and selection calls."""

    def __init__(
        self,
        directory: HostedModelDirectory,
        context: WorkspaceContext,
        policy_path: Path,
    ):
        self.directory, self.context, self.policy_path = directory, context, policy_path
        self.settings_path = policy_path.with_name("automatic-routing.json")
        self.settings = Settings.read(self.settings_path)
        self.preference_path = policy_path.with_name("simple-local-preference.json")
        self.preferences = read_simple_local_preferences(self.preference_path)
        self.forks_path = policy_path.with_name("model-forks.json")
        self.forks = read_forks(self.forks_path)
        # An unrelated provider grant must not re-run every installed model.
        policy = directory.policy
        scope = content_hash(
            [
                str(context.workspace_id),
                str(context.principal_id),
                min(48, policy.max_output_tokens),
                min(60, policy.max_timeout_seconds),
            ]
        )
        self.evidence = Evidence(directory.database, context, scope, self.settings)
        self.discovery = Discovery(directory, context, self.evidence)
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.lock = threading.Lock()
        self.version = 0
        self.scanned = 0.0
        self.candidates: list[Candidate] = []
        self.scores: list[Score] = []
        self.held: dict[str, str] = {}
        self.state = "starting" if self.settings.enabled else "disabled"

    def invalidate(self, provider: str) -> None:
        self.directory.invalidate_provider(provider)
        with self.lock:
            self.version += 1
            self.scanned = 0
            self.scores = [s for s in self.scores if s.model.provider != provider]
        self.wake.set()

    def _current(self) -> bool:
        return (
            HostedPolicy.read(self.policy_path).fingerprint == self.directory.policy.fingerprint
            and Settings.read(self.settings_path) == self.settings
            and read_simple_local_preferences(self.preference_path) == self.preferences
            and read_forks(self.forks_path) == self.forks
        )

    def _idle(self) -> bool:
        with self.directory.database.transaction(self.context) as conn:
            row = conn.execute(
                """SELECT NOT EXISTS (
                SELECT 1 FROM jobs WHERE workspace_id=%s AND state IN ('queued','running','cancelling'))
                AND NOT EXISTS (SELECT 1 FROM routed_reasoning_runs WHERE workspace_id=%s AND state='active')
                AND NOT EXISTS (SELECT 1 FROM reasoning_runtime_runs WHERE workspace_id=%s AND state='running'
                AND lease_until>clock_timestamp()) AS idle""",
                (self.context.workspace_id,) * 3,
            ).fetchone()
        return bool(row and row["idle"])

    def _clear(self, state: str) -> None:
        with self.lock:
            changed = self.state != state
            self.scanned = 0
            self.scores = []
            self.state = state
        if changed and state == "configuration_changed_restart_required":
            notify_event("routing.restart_required")

    def step(self) -> bool:
        """Refresh membership and perform at most one pre-reserved inference."""
        if not self.settings.enabled or self.stop.is_set():
            return False
        if not self._current():
            self._clear("configuration_changed_restart_required")
            return False
        with self.lock:
            version = self.version
            refresh = not self.scanned or time.monotonic() - self.scanned >= 30
        from potbot.models.placement_runtime import strict_required

        placement_held = strict_required()
        if refresh or (placement_held and any(model.local for model in self.candidates)):
            candidates, held = self.discovery.scan()
            if placement_held:
                candidates = [candidate for candidate in candidates if not candidate.local]
                held["managed_placement"] = "backend_custody_unproven"
            with self.lock:
                if self.version != version:
                    return False
                self.candidates, self.held = candidates, held
                self.scanned = time.monotonic()
        idle = self._idle()
        capacity = (
            benchmark_capacity(self.settings.minimum_available_ram_mib, self.directory.policy)
            if idle and any(m.local for m in self.candidates)
            else None
        )
        portable, portable_held = load_portable_quality(
            self.policy_path.with_name("portable-quality"),
            self.context,
            self.candidates,
            self.settings,
        )
        native, native_held = load_native_quality(
            self.policy_path.with_name("native-quality"),
            self.context,
            self.candidates,
            self.settings,
            self.directory.policy,
        )
        portable.update(native)
        portable_held.update(native_held)
        scores, attempt = self.evidence.inspect(
            self.candidates,
            reserve=idle and not self.stop.is_set(),
            capacity=capacity,
            portable=portable,
        )
        with self.lock:
            if version == self.version:
                self.scores = scores
                self.held = {
                    **{
                        k: v
                        for k, v in self.held.items()
                        if not k.startswith(("portable:", "native:"))
                    },
                    **portable_held,
                }
                self.state = "benchmarking" if attempt else ("watching" if idle else "busy")
        if not attempt:
            return False

        def cancelled() -> bool:
            return self.stop.is_set() or self.version != version

        grade = None
        deferred = None
        try:
            if not cancelled() and self._current():
                result = self.discovery.measure(
                    attempt.score, cancelled, idle=lambda: self._current() and self._idle()
                )
                if not cancelled() and self._current():
                    grade = result
        except ProbeDeferred as exc:
            deferred = str(exc)
        except Exception:
            # Failures may contain sensitive provider data. Retain the count only.
            pass
        finally:
            if deferred is None:
                self.evidence.finish(attempt, grade)
            else:
                self.evidence.defer(attempt)
        if deferred is not None:
            with self.lock:
                if self.version == version:
                    self.state = deferred
            return False
        if grade is None:
            with self.lock:
                self.scanned = 0
        scores, _ = self.evidence.inspect(self.candidates, capacity=capacity, portable=portable)
        with self.lock:
            if self.version != version:
                return True
            self.scores = scores
        # Announce a settled change for the measured route, never each probe
        # or a new scan of existing evidence. A pass does not grant access.
        before = attempt.score
        for score in scores:
            if (score.model, score.role, score.level) == (before.model, before.role, before.level):
                if score.status != before.status and score.status not in ("pending", "retry"):
                    notify_event("routing." + score.status)
                break
        return True

    def _run(self) -> None:
        while not self.stop.is_set():
            self.wake.clear()
            try:
                delay = 2 if self.step() else 30
            except Exception:
                self._clear("unavailable")
                delay = 30
            if not self.stop.is_set():
                self.wake.wait(delay)

    def install(self, app: FastAPI) -> None:
        previous = app.router.lifespan_context

        @asynccontextmanager
        async def lifespan(application: FastAPI) -> AsyncIterator[Any]:
            async with previous(application) as state:
                self.stop.clear()
                worker = threading.Thread(target=self._run, name="potbot-routing", daemon=True)
                worker.start()
                try:
                    yield state
                finally:
                    self.stop.set()
                    self.wake.set()
                    await asyncio.to_thread(worker.join)
                    self._clear("stopped")

        app.router.lifespan_context = lifespan

    def catalog(self, c: WorkspaceContext) -> dict[str, Any]:
        listing = self.directory.catalog(c)
        if c == self.context:
            with self.lock:
                fresh = bool(self.scanned and time.monotonic() - self.scanned <= 120)
                hold = None
                if not fresh:
                    if self.state in ("disabled", "configuration_changed_restart_required"):
                        hold = self.state
                    else:
                        hold = "stale" if self.scanned else "awaiting_scan"
                details = {
                    role: {
                        level: _branch(
                            [s for s in self.scores if s.role == role and s.level == level],
                            self.settings.targets.target(level),
                            hold,
                            self.preferences.get(role)
                            if level == "simple" and not self.settings.specialized_routing
                            else None,
                        )
                        for level in LEVELS
                    }
                    for role in MODEL_ROLES
                }
                listing["automatic_routing"] = {
                    "suite": SUITE,
                    "state": self.state,
                    "fresh": fresh,
                    "decision_basis": "last_scan",
                    "decisions": details,
                    "decision_tree": {
                        role: {
                            level: [
                                {"provider": choice["provider"], "model": choice["model"]}
                                for choice in [branch["preferred"], *branch["fallbacks"]]
                                if choice is not None
                            ]
                            for level, branch in levels.items()
                        }
                        for role, levels in details.items()
                    },
                    "targets": self.settings.targets.percentages(),
                    "minimum_available_ram_mib": self.settings.minimum_available_ram_mib,
                    "measure_runner_memory": self.settings.measure_runner_memory,
                    "maximum_runner_mib": self.settings.maximum_runner_mib,
                    "held": dict(self.held),
                    "results": [
                        {**s.view(), "runtime_sha256": route_runtime_identity(c, s.model)}
                        for s in self.scores
                    ],
                }
            from potbot.models.placement_runtime import readiness

            listing["managed_placement"] = readiness()
        return listing

    def select(
        self, c: WorkspaceContext, role: str, query: str | None, level: str | None = None
    ) -> list[Candidate]:
        """Restrict Auto to live deployments with role-specific passing evidence."""
        if c != self.context:
            raise ScopeDeniedError("Automatic model selection is workspace scoped")
        if role not in MODEL_ROLES:
            raise InvalidInputError("Unknown routing specialization")
        if level is not None:
            resolved = ModelRequirement(role, level).difficulty
            level = None if resolved == "auto" else resolved
        if level is None and query is not None:
            level = difficulty(query)
        with self.lock:
            if not self.scanned or time.monotonic() - self.scanned > 120:
                return []
            scores = [
                s
                for s in self.scores
                if s.role == role and (level is None or s.level == level) and _eligible(s)
            ]
        if not scores or not self._current():
            return []
        from potbot.models.placement_runtime import strict_required

        placement_held = strict_required()
        result = []
        preference = (
            self.preferences.get(role)
            if level == "simple" and not self.settings.specialized_routing
            else None
        )
        for s, _ in _choices(scores, preference):
            if placement_held and s.model.local:
                continue
            if not _eligible(s):
                continue
            if s.uses_portable:
                if s.portable_quality is None or not s.portable_quality.current():
                    continue
                if s.model.local:
                    capacity = benchmark_capacity(
                        self.settings.minimum_available_ram_mib, self.directory.policy
                    )
                    if capacity is not None and capacity.hold(
                        s.model.name, s.model.revision, s.cold_bytes
                    ):
                        continue
            if s.model not in result and (
                self.discovery.current(s.model, live=True)
                if self.settings.specialized_routing
                else self.discovery.current(s.model)
            ):
                result.append(s.model)
        return result

    def select_forks(
        self,
        context: WorkspaceContext,
        role: str,
        query: str,
        options: dict[str, Any],
        output_bound: int,
    ) -> list[LiveFork]:
        """Use exact composite evidence even if its members lack solo qualification."""
        from potbot.domain.model_specialization import NODE_SPECIALIZATION
        from potbot.models.model_io_adapters import graph_profile_supported

        if context != self.context:
            raise ScopeDeniedError("Composite model selection is workspace scoped")
        specialization = NODE_SPECIALIZATION.get(role)
        if specialization is None or not self.settings.specialized_routing or not self.forks:
            return []
        with self.lock:
            if not self.scanned or time.monotonic() - self.scanned > 120:
                return []
            candidates = list(self.candidates)
        if not self._current():
            return []
        from potbot.models.placement_runtime import strict_required

        placement_held = strict_required()
        policy = self.directory.policy
        chosen = []
        level = difficulty(query)
        for approved in self.forks:
            recipe = approved.recipe
            if (
                not approved.current(context)
                or recipe.specialization != specialization
                or recipe.difficulty != level
                or approved.qualification.lower_bound < self.settings.targets.target(level) / 100
                or recipe.answer_contract_sha256 != fork_contract(role)
                or recipe.max_output_tokens > output_bound
            ):
                continue
            routes = []
            weight = 0
            required_cold: dict[tuple[str, str], int] = {}
            capacity = None
            for index, member in enumerate((*recipe.branches, recipe.adjudicator)):
                member_role = "adjudication" if index == len(recipe.branches) else specialization
                if not graph_profile_supported(member.io_profile, role):
                    break
                candidate = matching_member(
                    context,
                    candidates,
                    member,
                    policy,
                    member_role,
                    options,
                    recipe.max_output_tokens,
                )
                if candidate is None or not self.discovery.current(candidate, live=True):
                    break
                if member_role == "adjudication" and recipe.difficulty not in LEVELS:
                    break
                # Independent adjudication evidence is required in addition to
                # the exact composite's matched qualification.
                if member_role == "adjudication" and candidate not in self.select(
                    context, "adjudication", query, recipe.difficulty
                ):
                    break
                rule = policy.rule(candidate.provider, candidate.name, member_role)
                if (
                    rule.input_microunits_per_million
                    or rule.output_microunits_per_million
                    or (not candidate.local and not policy.allow_prompt_disclosure)
                ):
                    break
                if candidate.local:
                    if placement_held:
                        break
                    capacity = capacity or benchmark_capacity(
                        max(1024, self.settings.minimum_available_ram_mib), policy
                    )
                    if capacity is None or capacity.hold(
                        candidate.name, candidate.revision, candidate.size
                    ):
                        break
                    identity = (candidate.name, candidate.revision)
                    if identity not in capacity.resident:
                        assert candidate.size is not None
                        required_cold[identity] = candidate.size
                    if (
                        capacity.spare_bytes is None
                        or sum(required_cold.values()) > capacity.spare_bytes
                    ):
                        break
                weight += candidate.size or candidate.parameters or 2**60
                route = {
                    "provider": candidate.provider,
                    "model": candidate.name,
                    "protocol": rule.protocol,
                    "roles": [member_role],
                }
                if candidate.local:
                    route["ollama_manifest_sha256"] = candidate.revision
                else:
                    route["_benchmark_connection"] = candidate.revision
                routes.append(route)
            if len(routes) == len(recipe.branches) + 1:
                chosen.append((weight, recipe.digest, LiveFork(approved, tuple(routes))))
        return [entry[2] for entry in sorted(chosen, key=lambda entry: entry[:2])][:8]

    def select_atomic(
        self,
        c: WorkspaceContext,
        kind: str,
        query: str,
        requirement: ModelRequirement | None = None,
    ) -> list[Candidate]:
        """Qualified shortlist for a typed atomic model step; grants no tool authority."""
        from potbot.controller.atomic_tasks import atomic_specialization

        role = atomic_specialization(kind)
        if c != self.context:
            raise ScopeDeniedError("Automatic model selection is workspace scoped")
        if role is None:
            if requirement is not None:
                raise InvalidInputError(
                    "Deterministic or admitted-tool leaves cannot request model routing"
                )
            return []
        if requirement is None:
            return self.select(c, role, query)
        requested = requirement.resolved(role)
        assert requested.specialization is not None
        return self.select(c, requested.specialization, query, requested.difficulty)
