"""Bounded durable reasoning tree with revisioned steering and explicit claims.

This controller does not invoke a model. A qualified worker must execute a
claimed node and report its result with the matching claim token. Store the
state only inside a provisioned workspace's sandbox directory.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from potbot.domain.errors import InvalidInputError
from potbot.tools.temporary import allocate_file

NodeState = Literal["pending", "running", "completed", "rejected", "pruned", "indeterminate"]
SteeringDecision = Literal["spawn_hypothesis", "reopen_branch", "no_change", "needs_clarification"]


def fork_slots(count: int) -> tuple[str, ...]:
    if type(count) is not int or not 2 <= count <= 10:
        raise InvalidInputError("A model fork requires 2–10 branches")
    return ("left", "right", *(f"branch_{n}" for n in range(3, count + 1)))


@dataclass
class ReasoningNode:
    id: str
    parent_id: str | None
    hypothesis: str
    revision: int
    state: NodeState = "pending"
    claim_token: str | None = None
    result: str | None = None
    evidence: list[str] = field(default_factory=list)
    rejection_reason: str | None = None
    model_id: str | None = None
    max_tokens: int = 1024
    prompt_hash: str | None = None
    role: str | None = None
    assessment: dict[str, Any] | None = None
    depends_on: list[str] = field(default_factory=list)
    fork_id: str | None = None
    fork_slot: str | None = None
    recipe_sha256: str | None = None


class ReasoningTree:
    """Single-writer snapshot controller; never run concurrent writers on one path.

    The atomic replace protects against torn writes, but this is not a
    distributed lease or PostgreSQL transaction manager. Running nodes become
    indeterminate on recovery, never silently retried.
    """

    def __init__(
        self,
        path: Path,
        *,
        max_nodes: int = 32,
        max_depth: int = 5,
        token_budget: int = 20000,
        checkpoint: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        if max_nodes < 1 or max_depth < 1 or token_budget < 1:
            raise InvalidInputError("reasoning limits must be positive")
        self.path = Path(path)
        self._checkpoint = checkpoint
        self.max_nodes = max_nodes
        self.max_depth = max_depth
        self.token_budget = token_budget
        self.spent_tokens = 0
        self.revision = 0
        self.run_status = "running"
        self.nodes: dict[str, ReasoningNode] = {}
        self.steering: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.context_epoch = 0
        self.context_revisions: list[dict[str, Any]] = []

    @classmethod
    def load(cls, path: Path) -> ReasoningTree:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        tree = cls(
            path,
            max_nodes=data["max_nodes"],
            max_depth=data["max_depth"],
            token_budget=data["token_budget"],
        )
        tree.revision = data["revision"]
        tree.run_status = data.get("run_status", "running")
        tree.spent_tokens = data["spent_tokens"]
        tree.nodes = {n["id"]: ReasoningNode(**n) for n in data["nodes"]}
        tree.steering = data["steering"]
        tree.events = data["events"]
        tree.context_epoch = data.get("context_epoch", 0)
        tree.context_revisions = data.get("context_revisions", [])
        for node in tree.nodes.values():
            if node.state == "running":
                node.state = "indeterminate"
                tree._event("node.indeterminate", node.id)
        tree.save()
        return tree

    def _event(self, kind: str, subject: str) -> None:
        self.events.append(
            {
                "sequence": len(self.events) + 1,
                "type": kind,
                "subject": subject,
                "revision": self.revision,
            }
        )

    def save(self) -> None:
        from dataclasses import asdict

        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "max_nodes": self.max_nodes,
            "max_depth": self.max_depth,
            "token_budget": self.token_budget,
            "spent_tokens": self.spent_tokens,
            "revision": self.revision,
            "run_status": self.run_status,
            "nodes": [asdict(n) for n in self.nodes.values()],
            "steering": self.steering,
            "events": self.events,
            "context_epoch": self.context_epoch,
            "context_revisions": self.context_revisions,
        }
        fd, temporary = allocate_file(self.path.parent, prefix=".reasoning-")
        try:
            os.chmod(temporary, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        if self._checkpoint is not None:
            self._checkpoint(payload)

    def depth(self, parent_id: str | None) -> int:
        depth = 0
        seen: set[str] = set()
        while parent_id is not None:
            if parent_id in seen or parent_id not in self.nodes:
                raise InvalidInputError("invalid reasoning parent")
            seen.add(parent_id)
            depth += 1
            parent_id = self.nodes[parent_id].parent_id
        return depth

    def add(
        self,
        hypothesis: str,
        *,
        parent_id: str | None = None,
        model_id: str | None = None,
        max_tokens: int = 1024,
        prompt_hash: str | None = None,
        role: str | None = None,
    ) -> ReasoningNode:
        if not hypothesis.strip() or len(hypothesis) > 10000:
            raise InvalidInputError("hypothesis is required and bounded")
        if len(self.nodes) >= self.max_nodes or self.depth(parent_id) >= self.max_depth:
            raise InvalidInputError("reasoning tree size or depth exhausted")
        if max_tokens < 1 or max_tokens > self.token_budget:
            raise InvalidInputError("invalid node budget")
        if prompt_hash is not None and (
            len(prompt_hash) != 64 or any(c not in "0123456789abcdef" for c in prompt_hash)
        ):
            raise InvalidInputError("prompt identity must be SHA256")
        node = ReasoningNode(
            str(uuid4()),
            parent_id,
            hypothesis,
            self.revision,
            model_id=model_id,
            max_tokens=max_tokens,
            prompt_hash=prompt_hash,
            role=role,
        )
        self.nodes[node.id] = node
        self._event("node.created", node.id)
        self.save()
        return node

    def add_model_fork(
        self,
        recipe_sha256: str,
        model_ids: tuple[str, ...],
        *,
        parent_id: str | None = None,
        allowances: tuple[int, ...],
    ) -> tuple[ReasoningNode, ...]:
        """Atomically add parallel siblings and their dependent adjudicator."""
        if (
            self.run_status != "running"
            or not isinstance(recipe_sha256, str)
            or len(recipe_sha256) != 64
            or any(c not in "0123456789abcdef" for c in recipe_sha256)
            or not 3 <= len(model_ids) <= 11
            or any(not isinstance(m, str) or not m.strip() or len(m) > 1024 for m in model_ids)
            or len(set(model_ids[:-1])) != len(model_ids) - 1
            or len(allowances) != len(model_ids)
            or any(type(n) is not int or n < 1 for n in allowances)
            or len(self.nodes) + len(model_ids) > self.max_nodes
            or self.depth(parent_id) >= self.max_depth
        ):
            raise InvalidInputError("invalid bounded model fork")
        reserved = sum(n.max_tokens for n in self.nodes.values() if n.state == "running")
        if self.spent_tokens + reserved + sum(allowances) > self.token_budget:
            raise InvalidInputError("fork cannot reserve all three token allowances")
        fork_id = str(uuid4())
        nodes = tuple(
            ReasoningNode(
                str(uuid4()),
                parent_id,
                f"model-fork:{slot}",
                self.revision,
                model_id=model,
                max_tokens=allowance,
                role="model_fork",
                fork_id=fork_id,
                fork_slot=slot,
                recipe_sha256=recipe_sha256,
            )
            for slot, model, allowance in zip(
                (*fork_slots(len(model_ids) - 1), "join"), model_ids, allowances, strict=True
            )
        )
        join = nodes[-1]
        join.depends_on = [node.id for node in nodes[:-1]]
        cursor = len(self.events)
        for node in nodes:
            self.nodes[node.id] = node
            self._event("node.created", node.id)
        try:
            self.save()
        except Exception:
            for node in nodes:
                self.nodes.pop(node.id, None)
            del self.events[cursor:]
            raise
        return nodes

    def claim(self, node_id: str | None = None) -> ReasoningNode | None:
        if self.run_status != "running":
            return None
        # Reserve the full allowance; avoid overcommitting concurrent nodes.
        reserved = sum(n.max_tokens for n in self.nodes.values() if n.state == "running")
        for node in self.nodes.values():
            if (
                node.state == "pending"
                and (node_id is None or node_id == node.id)
                and all(
                    dep in self.nodes
                    and self.nodes[dep].state == "completed"
                    and self.nodes[dep].revision == self.revision
                    for dep in node.depends_on
                )
                and self.spent_tokens + reserved + node.max_tokens <= self.token_budget
            ):
                node.state = "running"
                node.claim_token = str(uuid4())
                self._event("node.started", node.id)
                self.save()
                return node
        return None

    def finish(
        self,
        node_id: str,
        claim_token: str,
        result: str,
        *,
        tokens: int,
        evidence: tuple[str, ...] = (),
    ) -> None:
        node = self.nodes[node_id]
        if node.state != "running" or node.claim_token != claim_token:
            raise InvalidInputError("stale or invalid reasoning claim")
        if not 0 <= tokens <= node.max_tokens:
            raise InvalidInputError("invalid measured usage; reconcile externally")
        self.spent_tokens += tokens
        node.state = "completed" if node.revision == self.revision else "indeterminate"
        node.result = result
        node.evidence = list(evidence)
        self._event("node.completed" if node.state == "completed" else "node.stale", node.id)
        self.save()

    def reject(self, node_id: str, reason: str) -> None:
        node = self.nodes[node_id]
        if node.state not in {"pending", "completed"} or not reason.strip():
            raise InvalidInputError("invalid rejection")
        node.state, node.rejection_reason = "rejected", reason
        self._event("node.rejected", node_id)
        self.save()

    def assess(self, node_id: str, assessment: dict[str, Any]) -> None:
        node = self.nodes[node_id]
        if node.state != "completed" or node.role != "investigator":
            raise InvalidInputError("only completed investigation branches may be assessed")
        if not isinstance(assessment, dict) or not 0 <= assessment.get("score", -1) <= 100:
            raise InvalidInputError("reasoning assessment must have a bounded score")
        node.assessment = assessment
        self._event("branch.assessed", node_id)
        self.save()

    def prune(self, node_id: str, reason: str) -> None:
        node = self.nodes[node_id]
        if node.state != "completed" or not isinstance(reason, str) or not reason.strip():
            raise InvalidInputError("only completed branches can be pruned")
        node.state = "pruned"
        node.rejection_reason = reason
        self._event("branch.pruned", node_id)
        self.save()

    def close(self, status: Literal["completed", "failed", "interrupted"]) -> None:
        if status not in {"completed", "failed", "interrupted"} or self.run_status != "running":
            raise InvalidInputError("invalid reasoning completion")
        cursor = len(self.events)
        self.run_status = status
        self._event("reasoning.run." + status, status)
        try:
            self.save()
        except Exception:
            self.run_status = "running"
            del self.events[cursor:]
            raise

    def record_context(self, component: dict[str, Any]) -> bool:
        """Retain a source-linked user fact without inventing a hypothesis.

        Identical text still retains the additional source, but only a changed
        material fact requests a new task-understanding revision.
        """
        for previous in self.context_revisions:
            if previous["component_id"] == component["id"]:
                if previous["text_sha256"] != component["text_sha256"]:
                    raise InvalidInputError("background context source changed")
                return False
        if len(self.context_revisions) >= 128:
            raise InvalidInputError("background context capacity exhausted")
        duplicate = any(
            c["text_sha256"] == component["text_sha256"] for c in self.context_revisions
        )
        material = bool(component["classification"]["requires_evaluation"]) and not duplicate
        previous_revision, previous_epoch = self.revision, self.context_epoch
        event_cursor = len(self.events)
        if material:
            self.revision += 1
        self.context_epoch = max(self.context_epoch, component["context_epoch"])
        self.context_revisions.append(
            {
                "component_id": component["id"],
                "request_id": component["source_request_id"],
                "principal_id": component["source_principal_id"],
                "text": component["text"],
                "text_sha256": component["text_sha256"],
                "start_byte": component["start_byte"],
                "end_byte": component["end_byte"],
                "context_epoch": component["context_epoch"],
                "revision": self.revision,
                "material": material,
                "duplicate": duplicate,
                "trust": "user_context_not_verified_evidence",
            }
        )
        self._event("reasoning.context.recorded", component["id"])
        try:
            self.save()
        except Exception:
            self.revision, self.context_epoch = previous_revision, previous_epoch
            self.context_revisions.pop()
            del self.events[event_cursor:]
            raise
        return material

    def confirm_not_started(self, node_id: str, reason: str) -> None:
        """Release a local claim only when its external dispatch never began."""
        node = self.nodes[node_id]
        if node.state != "running":
            raise InvalidInputError("reasoning node is not claimed")
        node.state = "rejected"
        node.claim_token = None
        node.rejection_reason = reason
        self._event("node.not_started", node_id)
        self.save()

    def confirm_indeterminate(self, node_id: str, reason: str) -> None:
        """Retain uncertainty without allowing a dependent join or replay."""
        node = self.nodes[node_id]
        if node.state != "running":
            raise InvalidInputError("reasoning node is not claimed")
        node.state = "indeterminate"
        node.rejection_reason = reason
        self._event("node.indeterminate", node_id)
        self.save()

    def interrupt(self) -> None:
        """Fence pending work; never claim an unknown in-flight call stopped."""
        for node in self.nodes.values():
            if node.state == "running":
                node.state = "indeterminate"
                self._event("node.indeterminate", node.id)
            elif node.state == "pending":
                node.state = "rejected"
                node.rejection_reason = "user interrupt before dispatch"
                self._event("node.not_started", node.id)
        self.close("interrupted")

    def steer(
        self,
        prompt: str,
        *,
        decision: SteeringDecision,
        explanation: str,
        branch_id: str | None = None,
        hypothesis: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        if not prompt.strip() or not explanation.strip():
            raise InvalidInputError("steering prompt and explanation are required")
        if decision not in {
            "spawn_hypothesis",
            "reopen_branch",
            "no_change",
            "needs_clarification",
        }:
            raise InvalidInputError("unknown steering decision")
        if request_id:
            for item in self.steering:
                if item["request_id"] == request_id:
                    if item["prompt"] != prompt:
                        raise InvalidInputError("steering idempotency conflict")
                    return item
        if decision == "spawn_hypothesis" and (not hypothesis or len(self.nodes) >= self.max_nodes):
            raise InvalidInputError("new hypothesis required and capacity available")
        if decision == "reopen_branch" and (
            branch_id not in self.nodes or self.nodes[branch_id].state not in {"rejected", "pruned"}
        ):
            raise InvalidInputError("only rejected or pruned branches may reopen")
        if decision in {"spawn_hypothesis", "reopen_branch"}:
            self.revision += 1
        if decision == "spawn_hypothesis":
            self.add(hypothesis or "", parent_id=branch_id, max_tokens=min(1024, self.token_budget))
        elif decision == "reopen_branch":
            assert branch_id is not None
            old = self.nodes[branch_id]
            old.state = "pending"
            old.revision = self.revision
            old.claim_token = None
            old.assessment = None
            self._event("branch.reopened", branch_id)
        item = {
            "id": str(uuid4()),
            "request_id": request_id,
            "prompt": prompt,
            "decision": decision,
            "explanation": explanation,
            "branch_id": branch_id,
            "revision": self.revision,
        }
        self.steering.append(item)
        self._event("steering.responded", item["id"])
        self.save()
        return item
