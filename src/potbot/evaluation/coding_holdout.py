"""Signed holdout releases and exact-patch verdicts for local coding comparisons.

Only verifier inputs belong here. Signing keys, tests and raw grader results
stay with the independent owners. The host supplies trust and active status.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_gold_authentication import _hash, _policy, _verify
from potbot.evaluation.coding_comparison import Case, Plan, Verdict

Row = dict[str, Any]


@dataclass(frozen=True)
class Study:
    plan: Plan
    development: tuple[Case, ...]
    grader_commitment: str

    def assignment(self, trust: object) -> Row:
        policy = _policy(trust)
        if policy["workspace_id"] != str(self.plan.workspace):
            raise ScopeDeniedError("Coding study belongs to a different workspace")
        if (
            not isinstance(self.development, tuple)
            or not self.development
            or any(c.protected is not False for c in self.development)
        ):
            raise InvalidInputError("Supply the prior development cohort")
        protected = [c for c in self.plan.cases if c.protected]
        for case in (*self.development, *self.plan.cases):
            _hash(case.task, "coding task")
            _hash(case.source, "coding source")
        if (
            not protected
            or {c.task for c in protected} & {c.task for c in self.development}
            or {c.source for c in protected} & {c.source for c in self.development}
        ):
            raise InvalidInputError("Protected tasks and sources must be disjoint from development")
        return dict(
            schema="potbot.coding-holdout/1",
            plan=self.plan.fingerprint(),
            trust=content_hash(policy),
            development=content_hash([asdict(c) for c in self.development]),
            grader_commitment=_hash(self.grader_commitment, "private grader commitment"),
        )

    def author_message(self, trust: object) -> str:
        return f"Potbot coding holdout author v1\n{canonical_json(self.assignment(trust))}\n"

    def release_message(self, trust: object, author: object) -> str:
        policy = _policy(trust)
        _verify(
            author, policy["author"]["signer_sha256"], self.author_message(policy), "coding author"
        )
        statement = dict(
            assignment=content_hash(self.assignment(policy)), author=content_hash(author)
        )
        return f"Potbot coding holdout release v1\n{canonical_json(statement)}\n"

    def authenticate(self, trust: object, author: object, reviewer: object) -> str:
        policy = _policy(trust)
        message = self.release_message(policy, author)
        _verify(reviewer, policy["reviewer"]["signer_sha256"], message, "coding reviewer")
        return content_hash([message, reviewer])


@dataclass(frozen=True)
class Decision:
    task: str
    patch: str
    passed: bool
    evidence: str

    def message(self, release: str) -> str:
        if type(self.passed) is not bool:
            raise InvalidInputError("An explicit coding verdict is required")
        for name, value in (
            ("release", release),
            ("task", self.task),
            ("patch", self.patch),
            ("evidence", self.evidence),
        ):
            _hash(value, name)
        return f"Potbot coding patch verdict v1\n{canonical_json([release, asdict(self)])}\n"


@dataclass(frozen=True)
class SignedReview:
    """Use release and grade together at A08 submission and advisory review."""

    study: Study
    trust: Row
    author: Row
    reviewer: Row
    current: Callable[[str], bool]
    lookup: Callable[[str, str, str], tuple[Decision, Row]]

    def _active(self, plan: str) -> str:
        if plan != self.study.plan.fingerprint():
            raise ScopeDeniedError("Coding plan changed after review")
        digest = self.study.authenticate(self.trust, self.author, self.reviewer)
        if self.current(digest) is not True:
            raise ScopeDeniedError("Coding holdout release is inactive")
        return digest

    def release(self, plan: str) -> bool:
        self._active(plan)
        return True

    def grade(self, task: str, diff: str) -> Verdict:
        plan = self.study.plan
        if task not in {case.task for case in plan.cases} or not diff.strip():
            raise ScopeDeniedError("Unknown coding task or empty patch")
        digest = self._active(plan.fingerprint())
        patch = content_hash(diff)
        decision, proof = self.lookup(digest, task, patch)
        if decision.task != task or decision.patch != patch:
            raise ScopeDeniedError("Coding decision does not match the submitted patch")
        message = decision.message(digest)
        _verify(proof, self.trust["reviewer"]["signer_sha256"], message, "coding verdict")
        if self._active(plan.fingerprint()) != digest:
            raise ScopeDeniedError("Coding release changed during review")
        return Verdict(
            plan.grader,
            task,
            patch,
            decision.passed,
            review_sha256=content_hash([message, proof]),
            plan_sha256=plan.fingerprint(),
        )
