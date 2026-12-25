"""Durable, rate-limited evidence for automatic model selection.

PostgreSQL holds aggregates and opaque identities. Reserve each attempt
before inference. A crash consumes budget but never supplies a passing grade.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_model_bench import RoutingTargets, _wilson_lower
from potbot.evaluation.routing_portable_receipts import PortableQuality
from potbot.evaluation.routing_probes import LEVELS, SUITE, sample_size
from potbot.evaluation.routing_resources import MIB, Capacity
from potbot.persistence.database import Database


@dataclass(frozen=True)
class Settings:
    targets: RoutingTargets = RoutingTargets()
    local_daily: int = 512
    hosted_daily: int = 48
    confirmed_free: dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    specialized_routing: bool = False
    portable_quality_trust: dict[str, str] = field(default_factory=dict)
    native_quality_trust: dict[str, str] = field(default_factory=dict)
    minimum_available_ram_mib: int = 512
    measure_runner_memory: bool = False
    maximum_runner_mib: int | None = None

    @classmethod
    def read(cls, path: Path) -> Settings:
        if not path.exists():
            return cls()
        try:
            if path.stat().st_size > 16384:
                raise ValueError
            raw = json.loads(path.read_bytes())
            if type(raw) is not dict:
                raise ValueError
            s = cls(targets=RoutingTargets(**raw.pop("targets", {})), **raw)
            if (
                type(s.enabled) is not bool
                or type(s.specialized_routing) is not bool
                or not isinstance(s.native_quality_trust, dict)
                or len(s.native_quality_trust) > 32
                or any(
                    not isinstance(k, str)
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\.json", k)
                    or not isinstance(v, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", v)
                    for k, v in s.native_quality_trust.items()
                )
                or not isinstance(s.portable_quality_trust, dict)
                or len(s.portable_quality_trust) > 32
                or any(
                    not isinstance(k, str)
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\.json", k)
                    or not isinstance(v, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", v)
                    for k, v in s.portable_quality_trust.items()
                )
                or type(s.measure_runner_memory) is not bool
                or type(s.minimum_available_ram_mib) is not int
                or not 0 <= s.minimum_available_ram_mib <= 2**31
                or (
                    s.maximum_runner_mib is not None
                    and (
                        type(s.maximum_runner_mib) is not int
                        or not 1 <= s.maximum_runner_mib <= 2**31
                        or not s.measure_runner_memory
                    )
                )
                or any(
                    type(x) is not int or not 0 <= x <= 4096
                    for x in (s.local_daily, s.hosted_daily)
                )
                or not isinstance(s.confirmed_free, dict)
                or any(
                    not k or not isinstance(v, str) or not v.strip() or len(v) > 100
                    for k, v in s.confirmed_free.items()
                )
            ):
                raise ValueError
        except (TypeError, ValueError, InvalidInputError):
            raise InvalidInputError("Invalid automatic-routing.json settings") from None
        return s


@dataclass(frozen=True)
class Candidate:
    provider: str
    name: str
    revision: str
    roles: tuple[str, ...]
    parameters: int | None = None
    size: int | None = None
    granted: bool = True
    profile: str = ""

    @property
    def local(self) -> bool:
        return self.provider == "ollama"


@dataclass(frozen=True)
class Grade:
    passed: bool
    tokens: int
    elapsed_ms: int
    loaded_bytes: int | None = None
    runner_peak_bytes: int | None = None

    def __post_init__(self) -> None:
        for reading in (self.loaded_bytes, self.runner_peak_bytes):
            if reading is not None and (type(reading) is not int or not 0 < reading < 2**63):
                raise InvalidInputError("Invalid benchmark memory reading")


@dataclass(frozen=True)
class Score:
    model: Candidate
    role: str
    level: str
    target: int
    total: int = 0
    passed: int = 0
    tokens: int = 0
    elapsed_ms: int = 0
    errors: int = 0
    retry_after: float = 0
    loaded_samples: int = 0
    loaded_max_bytes: int | None = None
    runner_samples: int = 0
    runner_peak_bytes: int | None = None
    maximum_runner_mib: int | None = None
    deployment_peak_bytes: int | None = None
    benchmark_hold: str | None = None
    cold_bytes: int | None = None
    portable_quality: PortableQuality | None = None

    @property
    def uses_portable(self) -> bool:
        return (
            self.portable_quality is not None
            and self.model.granted
            and self.total < sample_size(self.target)
            and self.passed == self.total
            and self.errors == 0
            and self.maximum_runner_mib is None
            and self.portable_quality.lower_95 >= self.target / 100
            and self.portable_quality.expires_at > time.time()
        )

    @property
    def status(self) -> str:
        n = sample_size(self.target)
        if not n:
            return "unattainable_target"
        if self.model.local and self.maximum_runner_mib is not None:
            peak = self.deployment_peak_bytes or self.runner_peak_bytes
            if peak is not None and peak > self.maximum_runner_mib * MIB:
                return "runner_limit_exceeded"
            if self.total and (not peak or self.runner_samples != self.total):
                return "runner_unverified"
        if self.errors >= 3:
            return "unavailable"
        if self.total == n:
            return (
                "qualified"
                if _wilson_lower(self.passed, n) >= self.target / 100
                else "below_target"
            )
        if _wilson_lower(self.passed + n - self.total, n) < self.target / 100:
            return "below_target"
        if self.uses_portable:
            return "qualified"
        return "retry" if self.errors else "pending"

    def rank(self, *, runner: bool = False, loaded: bool = False) -> tuple[Any, ...]:
        # Missing size data never implies a zero footprint. Hosted model sizes
        # are generally opaque. Compare their measured tokens and time instead.
        return (
            not self.model.local,
            self.model.parameters or float("inf"),
            self.runner_peak_bytes if runner else None,
            self.loaded_max_bytes if loaded else None,
            self.model.size or float("inf"),
            float("inf") if self.uses_portable and not self.total else self.tokens,
            float("inf") if self.uses_portable and not self.total else self.elapsed_ms,
            -self.passed,
            self.model.provider,
            self.model.name,
        )

    def view(self) -> dict[str, Any]:
        return {
            "provider": self.model.provider,
            "model": self.model.name,
            "role": self.role,
            "difficulty": self.level,
            "target_percent": self.target,
            "required": sample_size(self.target),
            "completed": self.total,
            "passed": self.passed,
            "status": self.status,
            "granted": self.model.granted,
            "parameters": self.model.parameters,
            "stored_bytes": self.model.size,
            "loaded_samples": self.loaded_samples,
            "loaded_max_bytes": self.loaded_max_bytes,
            "runner_samples": self.runner_samples,
            "runner_peak_bytes": self.runner_peak_bytes,
            "deployment_peak_bytes": self.deployment_peak_bytes,
            "benchmark_hold": self.benchmark_hold,
            "cold_estimate_bytes": self.cold_bytes,
            "tokens": self.tokens,
            "elapsed_ms": self.elapsed_ms,
            "lower_95": _wilson_lower(self.passed, self.total) if self.total else None,
            **(
                {"quality_evidence": self.portable_quality.view()}
                if self.uses_portable and self.portable_quality is not None
                else {}
            ),
        }


def ranked(scores: Sequence[Score]) -> list[Score]:
    """Use the same order for dispatch and the operator's decision tree."""
    return [score for score, _ in ranked_choices(scores)]


def ranked_choices(scores: Sequence[Score]) -> list[tuple[Score, str]]:
    """Report the first difference from the next choice using the whole cohort."""

    # The caller supplies one decision branch or an unfiltered model listing.
    # A missing measurement only affects models in the same parameter band.
    def group(s: Score) -> int | None:
        return s.model.parameters

    no_peak = {
        group(s)
        for s in scores
        if s.model.local and (not s.runner_peak_bytes or s.runner_samples != s.total)
    }
    no_size = {
        group(s)
        for s in scores
        if s.model.local and (not s.loaded_max_bytes or s.loaded_samples != s.total)
    }

    def key(s: Score) -> tuple[Any, ...]:
        return s.rank(
            runner=s.model.local and group(s) not in no_peak,
            loaded=s.model.local and group(s) not in no_size,
        )

    criteria = (
        "local",
        "parameters",
        "runner_peak_bytes",
        "loaded_max_bytes",
        "stored_bytes",
        "tokens",
        "elapsed_ms",
        "passed",
        "provider",
        "model",
    )
    ordered = sorted(scores, key=key)
    choices = []
    for index, score in enumerate(ordered):
        reason = "only_eligible" if len(ordered) == 1 else "last_eligible"
        if index + 1 < len(ordered):
            comparison = zip(criteria, key(score), key(ordered[index + 1]), strict=True)
            reason = next((field for field, a, b in comparison if a != b), "tied")
        choices.append((score, reason))
    return choices


@dataclass(frozen=True)
class Attempt:
    key: str
    ticket: str
    score: Score
    day: int


class Evidence:
    """A locked row per workspace and principal serializes short state changes.

    The row is released before any provider call. Reservations share the same
    daily quota even across restarts, concurrent workers or a settings change.
    """

    def __init__(
        self,
        database: Database,
        context: WorkspaceContext,
        scope: str,
        settings: Settings,
        clock: Callable[[], float] = time.time,
    ):
        self.database, self.context = database, context
        self.scope, self.settings, self.clock = scope, settings, clock

    @contextmanager
    def transaction(self) -> Iterator[dict[str, Any]]:
        owner = (self.context.workspace_id, self.context.principal_id)
        with self.database.transaction(self.context) as conn:
            conn.execute(
                """INSERT INTO automatic_routing_state (workspace_id,principal_id)
                VALUES (%s,%s) ON CONFLICT (workspace_id,principal_id) DO NOTHING""",
                owner,
            )
            row = conn.execute(
                """SELECT ledger FROM automatic_routing_state
                WHERE workspace_id=%s AND principal_id=%s FOR UPDATE""",
                owner,
            ).fetchone()
            if not row or not isinstance(row["ledger"], dict):
                raise ScopeDeniedError("Automatic routing state is unavailable")
            state = row["ledger"]
            before = json.dumps(state, allow_nan=False)
            yield state
            updated = json.dumps(state, allow_nan=False)
            if updated != before:
                result = conn.execute(
                    """UPDATE automatic_routing_state SET ledger=%s::jsonb
                    WHERE workspace_id=%s AND principal_id=%s""",
                    (updated, *owner),
                )
                if result.rowcount != 1:
                    raise ScopeDeniedError("Automatic routing state could not be saved")

    def confirmed(self, provider: str, connection: str) -> bool:
        ref = self.settings.confirmed_free.get(provider)
        if not ref:
            return False
        # Never carry a free-project confirmation across a key rotation.
        with self.transaction() as state:
            key = content_hash([provider, ref])
            return bool(
                state.setdefault("confirmations", {}).setdefault(key, connection) == connection
            )

    def inspect(
        self,
        candidates: Sequence[Candidate],
        *,
        reserve: bool = False,
        capacity: Capacity | None = None,
        portable: dict[tuple[Candidate, str, str], PortableQuality] | None = None,
    ) -> tuple[list[Score], Attempt | None]:
        scores = []
        records: list[tuple[str, Score]] = []
        peaks: dict[tuple[str, str], int] = {}
        sizes: dict[tuple[str, str], int] = {}
        todo = []
        with self.transaction() as state:
            now = self.clock()
            prior = state.setdefault("evidence", {})
            for key, row in list(prior.items()):
                if row["touched"] < now - 90 * 86400:
                    del prior[key]
                elif row.get("errors", 0) >= 3 and row["touched"] < now - 86400:
                    row["errors"] = 0
            for m in candidates:
                profile = m.profile
                if m.local and self.settings.measure_runner_memory:
                    # A strict cohort requires verified measurements on every
                    # dispatch. Changing the byte ceiling reuses this evidence.
                    profile = content_hash(
                        [profile, "runner-rss-v1", self.settings.maximum_runner_mib is not None]
                    )
                for role in m.roles:
                    for level in LEVELS:
                        target = self.settings.targets.target(level)
                        key = content_hash(
                            [
                                SUITE,
                                self.scope,
                                m.provider,
                                m.name,
                                m.revision,
                                profile,
                                role,
                                level,
                                target,
                            ]
                        )
                        row = prior.get(key, {})
                        score = Score(
                            m,
                            role,
                            level,
                            target,
                            total=row.get("total", 0),
                            passed=row.get("passed", 0),
                            tokens=row.get("tokens", 0),
                            elapsed_ms=row.get("elapsed_ms", 0),
                            errors=row.get("errors", 0),
                            retry_after=row.get("retry_after", 0),
                            loaded_samples=row.get("loaded_samples", 0),
                            loaded_max_bytes=row.get("loaded_max_bytes"),
                            runner_samples=row.get("runner_samples", 0),
                            runner_peak_bytes=row.get("runner_peak_bytes"),
                        )
                        records.append((key, score))
                        if m.local:
                            if score.runner_peak_bytes:
                                peaks[m.revision, m.profile] = max(
                                    peaks.get((m.revision, m.profile), 0), score.runner_peak_bytes
                                )
                            if score.loaded_max_bytes:
                                sizes[m.revision, m.profile] = max(
                                    sizes.get((m.revision, m.profile), 0), score.loaded_max_bytes
                                )
            for key, score in records:
                m = score.model
                if m.local:
                    cold = (
                        max(
                            m.size or 0,
                            sizes.get((m.revision, m.profile), 0),
                            peaks.get((m.revision, m.profile), 0),
                        )
                        or None
                    )
                    score = replace(
                        score,
                        maximum_runner_mib=self.settings.maximum_runner_mib,
                        deployment_peak_bytes=peaks.get((m.revision, m.profile)),
                        cold_bytes=cold,
                    )
                    if capacity is not None and score.status in ("pending", "retry"):
                        score = replace(
                            score, benchmark_hold=capacity.hold(m.name, m.revision, cold)
                        )
                if (
                    portable
                    and self.settings.specialized_routing
                    and not (m.local and self.settings.measure_runner_memory)
                ):
                    score = replace(
                        score, portable_quality=portable.get((m, score.role, score.level))
                    )
                scores.append(score)
                if (
                    reserve
                    and score.benchmark_hold is None
                    and score.status in ("pending", "retry")
                    and score.retry_after <= now
                ):
                    todo.append((key, score))
            if not todo or state.get("active", {}).get("expires", 0) > now:
                return scores, None
            # Small batches avoid repeatedly loading different weights. Give
            # newcomers a turn before another batch of a tested deployment.
            day = int(now // 86400)
            quota = state.setdefault("quota", {})
            for key, score in sorted(
                todo,
                key=lambda x: (
                    x[1].total // 8,
                    x[1].model.parameters or float("inf"),
                    x[1].model.provider,
                    x[1].model.name,
                    x[1].total,
                ),
            ):
                pool = "local" if score.model.local else "hosted"
                limit = (
                    self.settings.local_daily if score.model.local else self.settings.hosted_daily
                )
                used = quota.get(pool, {})
                count = used["count"] if used.get("day") == day else 0
                if count >= limit:
                    continue
                ticket = uuid4().hex
                state["active"] = {"ticket": ticket, "key": key, "expires": now + 1200}
                quota[pool] = {"day": day, "count": count + 1}
                prior.setdefault(key, {"touched": now})
                return scores, Attempt(key, ticket, score, day)
        return scores, None

    @staticmethod
    def _release(state: dict[str, Any], attempt: Attempt, now: float) -> bool:
        active = state.get("active")
        if (
            not active
            or active["ticket"] != attempt.ticket
            or active["key"] != attempt.key
            or active["expires"] <= now
        ):
            return False
        del state["active"]
        return True

    def defer(self, attempt: Attempt) -> None:
        """Release only an unused claim. Never refund a later day's quota."""
        with self.transaction() as state:
            now = self.clock()
            if self._release(state, attempt, now):
                pool = "local" if attempt.score.model.local else "hosted"
                used = state["quota"][pool]
                if used["day"] == attempt.day and used["count"] > 0:
                    used["count"] -= 1
                state["evidence"][attempt.key]["retry_after"] = now + 300

    def finish(self, attempt: Attempt, grade: Grade | None) -> None:
        with self.transaction() as state:
            now = self.clock()
            if not self._release(state, attempt, now):
                return
            row = state["evidence"][attempt.key]
            row["touched"] = now
            if grade is None or (
                attempt.score.maximum_runner_mib is not None and grade.runner_peak_bytes is None
            ):
                errors = row.get("errors", 0)
                row.update(errors=errors + 1, retry_after=now + 60 * (5**errors))
                return
            row.update(
                total=row.get("total", 0) + 1,
                passed=row.get("passed", 0) + int(grade.passed),
                tokens=row.get("tokens", 0) + grade.tokens,
                elapsed_ms=row.get("elapsed_ms", 0) + grade.elapsed_ms,
                errors=0,
                retry_after=0,
            )
            if attempt.score.model.local:
                for count_key, peak_key, value in (
                    ("loaded_samples", "loaded_max_bytes", grade.loaded_bytes),
                    ("runner_samples", "runner_peak_bytes", grade.runner_peak_bytes),
                ):
                    if value is not None:
                        row[count_key] = row.get(count_key, 0) + 1
                        row[peak_key] = max(row.get(peak_key, 0), value)
