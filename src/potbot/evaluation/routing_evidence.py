"""Durable, rate-limited evidence for automatic model selection.

Only aggregate counts and opaque identities go to disk. Reserve each attempt
before inference. A crash consumes budget but never supplies a passing grade.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_model_bench import RoutingTargets, _wilson_lower
from potbot.evaluation.routing_probes import LEVELS, SUITE, sample_size
from potbot.evaluation.routing_resources import MIB, Capacity
from potbot.tools.temporary import create_directory


@dataclass(frozen=True)
class Settings:
    targets: RoutingTargets = RoutingTargets()
    local_daily: int = 512
    hosted_daily: int = 48
    confirmed_free: dict[str, str] = field(default_factory=dict)
    enabled: bool = True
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
            self.tokens,
            self.elapsed_ms,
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
        }


def ranked(scores: Sequence[Score]) -> list[Score]:
    """Use only complete measurements within each comparable local group."""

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
    return sorted(
        scores,
        key=lambda s: s.rank(
            runner=s.model.local and group(s) not in no_peak,
            loaded=s.model.local and group(s) not in no_size,
        ),
    )


@dataclass(frozen=True)
class Attempt:
    key: str
    ticket: str
    score: Score
    day: int


class Evidence:
    def __init__(
        self, path: Path, scope: str, settings: Settings, clock: Callable[[], float] = time.time
    ):
        self.path, self.scope, self.settings, self.clock = path, scope, settings, clock

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        create_directory(self.path.parent)
        with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS evidence (
                id TEXT PRIMARY KEY, total INTEGER DEFAULT 0, passed INTEGER DEFAULT 0,
                tokens INTEGER DEFAULT 0, ms INTEGER DEFAULT 0, errors INTEGER DEFAULT 0,
                retry REAL DEFAULT 0, touched REAL NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS footprints (
                id TEXT PRIMARY KEY REFERENCES evidence(id) ON DELETE CASCADE,
                loaded_samples INTEGER NOT NULL, loaded_max INTEGER,
                runner_samples INTEGER NOT NULL, runner_peak INTEGER)""")
            db.execute(
                "CREATE TABLE IF NOT EXISTS quota (pool TEXT PRIMARY KEY,day INTEGER,n INTEGER)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS active (slot INTEGER PRIMARY KEY,ticket TEXT,expires REAL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS confirmations (ref TEXT PRIMARY KEY,connection TEXT)"
            )
            yield db

    def confirmed(self, provider: str, connection: str) -> bool:
        # A free-project confirmation cannot silently follow a key rotation.
        ref = self.settings.confirmed_free.get(provider)
        if not ref:
            return False
        with self.transaction() as db:
            key = content_hash([provider, ref])
            db.execute("INSERT OR IGNORE INTO confirmations VALUES (?,?)", (key, connection))
            return bool(
                db.execute(
                    "SELECT 1 FROM confirmations WHERE ref=? AND connection=?", (key, connection)
                ).fetchone()
            )

    def inspect(
        self,
        candidates: Sequence[Candidate],
        *,
        reserve: bool = False,
        capacity: Capacity | None = None,
    ) -> tuple[list[Score], Attempt | None]:
        now = self.clock()
        scores = []
        records: list[tuple[str, Score]] = []
        peaks: dict[str, int] = {}
        sizes: dict[str, int] = {}
        todo = []
        with self.transaction() as db:
            # Retire old deployments. Expired evidence requires a fresh benchmark.
            db.execute("DELETE FROM evidence WHERE touched<?", (now - 90 * 86400,))
            db.execute("UPDATE evidence SET errors=0 WHERE errors>=3 AND touched<?", (now - 86400,))
            prior = dict(
                (row[0], row[1:])
                for row in db.execute("""SELECT id,total,passed,tokens,ms,errors,retry,
                    coalesce(loaded_samples,0),loaded_max,coalesce(runner_samples,0),runner_peak
                    FROM evidence LEFT JOIN footprints USING(id)""")
            )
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
                        score = Score(m, role, level, target, *prior.get(key, ()))
                        records.append((key, score))
                        if m.local:
                            if score.runner_peak_bytes:
                                peaks[m.revision] = max(
                                    peaks.get(m.revision, 0), score.runner_peak_bytes
                                )
                            if score.loaded_max_bytes:
                                sizes[m.revision] = max(
                                    sizes.get(m.revision, 0), score.loaded_max_bytes
                                )
            for key, score in records:
                m = score.model
                if m.local:
                    cold = (
                        max(m.size or 0, sizes.get(m.revision, 0), peaks.get(m.revision, 0)) or None
                    )
                    score = replace(
                        score,
                        maximum_runner_mib=self.settings.maximum_runner_mib,
                        deployment_peak_bytes=peaks.get(m.revision),
                        cold_bytes=cold,
                    )
                    if capacity is not None and score.status in ("pending", "retry"):
                        score = replace(
                            score, benchmark_hold=capacity.hold(m.name, m.revision, cold)
                        )
                scores.append(score)
                if (
                    reserve
                    and score.benchmark_hold is None
                    and score.status in ("pending", "retry")
                    and score.retry_after <= now
                ):
                    todo.append((key, score))
            if not todo or db.execute("SELECT 1 FROM active WHERE expires>?", (now,)).fetchone():
                return scores, None
            # Small batches avoid repeatedly loading different weights. Give
            # newcomers a turn before another batch of a tested deployment.
            day = int(now // 86400)
            spent = dict(db.execute("SELECT pool,n FROM quota WHERE day=?", (day,)))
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
                if spent.get(pool, 0) >= limit:
                    continue
                ticket = uuid4().hex
                db.execute("INSERT OR REPLACE INTO active VALUES (1,?,?)", (ticket, now + 1200))
                db.execute(
                    "INSERT OR REPLACE INTO quota VALUES (?,?,?)",
                    (pool, day, spent.get(pool, 0) + 1),
                )
                db.execute("INSERT OR IGNORE INTO evidence(id,touched) VALUES (?,?)", (key, now))
                return scores, Attempt(key, ticket, score, day)
        return scores, None

    def defer(self, attempt: Attempt) -> None:
        """Release exactly one unused claim. A past day never refunds today's quota."""
        now = self.clock()
        with self.transaction() as db:
            if db.execute(
                "DELETE FROM active WHERE ticket=? AND expires>?", (attempt.ticket, now)
            ).rowcount:
                pool = "local" if attempt.score.model.local else "hosted"
                db.execute(
                    "UPDATE quota SET n=n-1 WHERE pool=? AND day=? AND n>0", (pool, attempt.day)
                )
                db.execute("UPDATE evidence SET retry=? WHERE id=?", (now + 300, attempt.key))

    def finish(self, attempt: Attempt, grade: Grade | None) -> None:
        now = self.clock()
        with self.transaction() as db:
            if not db.execute(
                "DELETE FROM active WHERE ticket=? AND expires>?", (attempt.ticket, now)
            ).rowcount:
                return
            if grade is None or (
                attempt.score.maximum_runner_mib is not None and grade.runner_peak_bytes is None
            ):
                db.execute(
                    "UPDATE evidence SET errors=errors+1,retry=?,touched=? WHERE id=?",
                    (now + 60 * (5**attempt.score.errors), now, attempt.key),
                )
            else:
                db.execute(
                    """UPDATE evidence SET total=total+1, passed=passed+?,
                    tokens=tokens+?, ms=ms+?, errors=0,retry=0,touched=? WHERE id=?""",
                    (int(grade.passed), grade.tokens, grade.elapsed_ms, now, attempt.key),
                )
                if attempt.score.model.local and (grade.loaded_bytes or grade.runner_peak_bytes):
                    db.execute(
                        """INSERT INTO footprints VALUES (?,?,?,?,?)
                        ON CONFLICT(id) DO UPDATE SET
                        loaded_samples=loaded_samples+excluded.loaded_samples,
                        loaded_max=nullif(max(coalesce(loaded_max,0),coalesce(excluded.loaded_max,0)),0),
                        runner_samples=runner_samples+excluded.runner_samples,
                        runner_peak=nullif(max(coalesce(runner_peak,0),coalesce(excluded.runner_peak,0)),0)""",
                        (
                            attempt.key,
                            int(grade.loaded_bytes is not None),
                            grade.loaded_bytes,
                            int(grade.runner_peak_bytes is not None),
                            grade.runner_peak_bytes,
                        ),
                    )
