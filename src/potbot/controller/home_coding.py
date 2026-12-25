"""Home coding lifecycle. Authorization comes from the current operator workspace only."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from threading import Event
from typing import TYPE_CHECKING, Any
from uuid import UUID

from potbot.controller.coding_loop import CodingLoop
from potbot.controller.coding_recovery import StatusReader, can_resume_edit
from potbot.controller.jobs import JobService
from potbot.controller.tasks import TaskService
from potbot.domain.auth import WorkspaceContext
from potbot.domain.coding_actions import MAX_TURNS, PROFILE, TOOLS_SHA, editable, text_files
from potbot.domain.coding_trial import Arm
from potbot.domain.errors import (
    InvalidInputError,
    RevisionConflictError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.domain.jobs import CODING_JOB, JobLease
from potbot.domain.operation_workbench import canonical_uuid
from potbot.domain.serialization import content_hash
from potbot.domain.tasks import ContractSpec, DeliverableType, Requirement, TaskStatus
from potbot.models.hosted_policy import HostedPolicy
from potbot.persistence.database import Database, RepositoryStore
from potbot.tools.coding_linux import CHECKS
from potbot.tools.coding_sandbox import CodingSandbox, coding_runner_assignment, portable
from potbot.workspace_sandbox import load_workspace_sandbox

if TYPE_CHECKING:
    from potbot.evaluation.routing_evidence import Candidate

PREFIX = "workspace://repository/"
_SCOPE = "workspace_id=%s AND principal_id=%s AND id=%s"


def _text(value: object, limit: int) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or "\x00" in value
        or len(value.encode()) > limit
    ):
        raise InvalidInputError("Coding text is empty or exceeds its byte limit")
    return value.strip()


def _owner(context: WorkspaceContext, identity: UUID) -> tuple[UUID, UUID, UUID]:
    return context.workspace_id, context.principal_id, identity


class HomeCoding:
    def __init__(
        self,
        database: Database,
        policy: HostedPolicy,
        *,
        status_reader: StatusReader | None = None,
        select: Callable[[WorkspaceContext, str, str | None], list[Candidate]] | None = None,
    ):
        self.select = select
        self.status_reader = status_reader
        self.db = database
        self.policy = policy
        self.jobs = JobService(database)
        self.distribution = os.environ.get("POTBOT_CODING_WSL")

    def models(self) -> list[str]:
        return [
            r.model
            for r in self.policy.rules
            if r.provider == "ollama" and "coding" in r.roles and r.ollama_manifest_sha256
        ]

    def catalog(self, c: WorkspaceContext) -> dict[str, Any]:
        sandbox = load_workspace_sandbox(self.db, c)
        with self.db.transaction(c) as conn:
            repositories = conn.execute(
                "SELECT id,name,source_uri FROM repositories WHERE workspace_id=%s AND source_uri LIKE %s ORDER BY name LIMIT 100",
                (c.workspace_id, PREFIX + "%"),
            ).fetchall()
            history = conn.execute(
                "SELECT id,binding->>'goal' AS goal FROM coding_runs WHERE workspace_id=%s AND principal_id=%s ORDER BY created_at DESC LIMIT 30",
                (c.workspace_id, c.principal_id),
            ).fetchall()
        available = []
        for repo in repositories:
            try:
                directory = portable(repo["source_uri"][len(PREFIX) :])
                path = sandbox.path("repository") / directory
                if (
                    sandbox.confine(path, area="repository", must_exist=True) == path
                    and path.is_dir()
                ):
                    available.append({"id": str(repo["id"]), "name": repo["name"]})
            except (InvalidInputError, ScopeDeniedError):
                continue
        return {
            "workspace": str(c.workspace_id),
            "principal": str(c.principal_id),
            "repositories": available,
            "models": self.models(),
            "runner": coding_runner_assignment(sys.platform, self.distribution),
            "checks": list(CHECKS),
            "history": [{"id": str(x["id"]), "goal": x["goal"]} for x in history],
        }

    def sandbox(self, c: WorkspaceContext, repo: UUID) -> CodingSandbox:
        source = RepositoryStore(self.db).get(c, repo)["source_uri"]
        if not source.startswith(PREFIX):
            raise ScopeDeniedError("Select a registered repository in the active workspace")
        return CodingSandbox(
            lambda: load_workspace_sandbox(self.db, c), source[len(PREFIX) :], self.distribution
        )

    def preflight(self, c: WorkspaceContext, repository: str, tracked: bool) -> dict[str, Any]:
        if type(tracked) is not bool:
            raise InvalidInputError("Choose a snapshot profile")
        adapter = self.sandbox(c, canonical_uuid(repository))
        snapshot, dirty = adapter.capture(tracked)
        scope = editable(text_files(snapshot))
        if not scope or len(scope) > 128:
            raise InvalidInputError("Select a repository with 1 to 128 editable Python files")
        return {
            "repository": repository,
            "revision": snapshot.manifest["commit_id"],
            "tracked": tracked,
            "digest": snapshot.content_digest,
            "dirty": dirty,
            "editable": scope,
            "sandbox": adapter.sandbox.key,
            "directory": adapter.directory,
            "distribution": self.distribution,
        }

    def start(
        self, c: WorkspaceContext, p: dict[str, Any], *, trial: Arm | None = None
    ) -> dict[str, Any]:
        if set(p) != {
            "repository",
            "tracked",
            "revision",
            "digest",
            "model",
            "checks",
            "goal",
            "acceptance",
            "run",
        }:
            raise InvalidInputError("Start requires the exact reviewed coding request")
        run = canonical_uuid(p["run"])
        model = p["model"]
        choices = self.models()
        checks = p["checks"]
        if (
            not isinstance(checks, list)
            or not 1 <= len(checks) <= len(CHECKS)
            or any(type(x) is not str or x not in CHECKS for x in checks)
            or len(set(checks)) != len(checks)
        ):
            raise InvalidInputError("Select distinct named checks")
        goal, acceptance = _text(p["goal"], 600), _text(p["acceptance"], 400)
        profile = trial.packet(checks) if trial else None
        request = content_hash([p, profile]) if trial else content_hash(p)
        existing = self._row(c, run, optional=True)
        if existing:
            if existing["binding"]["request"] != request:
                raise RevisionConflictError("A different request already uses this coding identity")
            return self.inspect(c, run)
        # Retries above retain their original binding even if the ranking changed.
        routing = "operator override"
        if model == "auto" and choices:
            routing = "first qualified local deployment"
            if self.select is None:
                model = choices[0]
            else:
                routing = "automatic benchmark selection"
                model = next(
                    (
                        m.name
                        for m in self.select(c, "coding", goal + "\n" + acceptance)
                        if m.local
                        and m.name in choices
                        and self.policy.rule("ollama", m.name, "coding").ollama_manifest_sha256
                        == m.revision
                    ),
                    None,
                )
                if model is None:
                    raise ScopeDeniedError(
                        "No local model meets the automatic coding target. Choose a permitted model explicitly."
                    )
        if model not in choices:
            raise ScopeDeniedError("Choose a qualified local coding model")
        rule = self.policy.rule("ollama", model, "coding")
        if trial and (trial.model != p["model"] or trial.pin != rule.ollama_manifest_sha256):
            raise ScopeDeniedError("Comparison deployment changed")
        pre = self.preflight(c, p["repository"], p["tracked"])
        if p["revision"] != pre["revision"] or p["digest"] != pre["digest"]:
            raise StateMismatchError("Repository changed. Inspect the new revision first")
        binding = {
            **pre,
            "workspace": str(c.workspace_id),
            "request": request,
            **({"trial": profile} if trial else {}),
            "model": model,
            "pin": rule.ollama_manifest_sha256,
            "routing": routing,
            "checks": checks,
            "goal": goal,
            "acceptance": acceptance,
            "profile": PROFILE,
            "tools": TOOLS_SHA,
        }
        contract = ContractSpec(
            goal,
            "git:" + pre["revision"],
            DeliverableType.PATCH,
            (Requirement("R1", goal, acceptance),),
            tuple(pre["editable"]),
            ("read", "patch", "test"),
            PROFILE,
            (
                ("calls", MAX_TURNS),
                ("tokens", 8192 * MAX_TURNS),
                ("tool_ms", 720000),
                ("concurrency", 4),
                ("inference_ms", MAX_TURNS * 300000),
                ("money_microunits", 0),
            ),
        )
        tasks = TaskService(self.db)
        key = f"coding-{run}"
        task = tasks.submit(c, UUID(pre["repository"]), contract, key)
        episode = UUID(task["task_id"])
        for i, status in enumerate((TaskStatus.INITIALIZING, TaskStatus.RUNNING)):
            tasks.transition(
                c, episode, i, status, "Isolated Home coding", idempotency_key=f"{key}-{i}"
            )
        self._enqueue(c, run, episode, UUID(task["current_contract"]["id"]), binding, 0, None)
        return self.inspect(c, run)

    def _enqueue(
        self,
        c: WorkspaceContext,
        run: UUID,
        episode: UUID,
        contract: UUID,
        binding: dict[str, Any],
        sequence: int,
        checkpoint: dict[str, Any] | None,
        previous: UUID | None = None,
    ) -> None:
        from psycopg.types.json import Jsonb

        def bind(conn: Any, job_id: UUID, active: UUID) -> None:
            if active != contract:
                raise StateMismatchError("Coding contract has changed")
            if checkpoint is None:
                conn.execute(
                    "INSERT INTO coding_runs(workspace_id,principal_id,id,job_id,episode_id,contract_revision_id,binding) VALUES(%s,%s,%s,%s,%s,%s,%s)",
                    (*_owner(c, run), job_id, episode, contract, Jsonb(binding)),
                )
            else:
                updated = conn.execute(
                    "UPDATE coding_runs SET job_id=%s,checkpoint=%s,pause_requested=false WHERE "
                    + _SCOPE
                    + " AND sequence=%s AND job_id=%s AND checkpoint->>'stage' = ANY(%s)",
                    (
                        job_id,
                        Jsonb(checkpoint),
                        *_owner(c, run),
                        sequence,
                        previous,
                        ["dispatch", "settled"] if "edit" in checkpoint else ["paused", "question"],
                    ),
                )
                if updated.rowcount != 1:
                    raise RevisionConflictError("The coding run advanced")

        self.jobs.submit(
            c,
            {
                "job_type": CODING_JOB,
                "episode_id": str(episode),
                "input": {"run": str(run), "binding": content_hash(binding), "sequence": sequence},
                "selected_models": [],
            },
            f"coding-{run}-{sequence}-{content_hash(checkpoint)[:12]}",
            trusted_operation=True,
            bind_coding=bind,
        )

    def _row(self, c: WorkspaceContext, run: UUID, *, optional: bool = False) -> dict[str, Any]:
        with self.db.transaction(c) as conn:
            row = conn.execute(
                "SELECT * FROM coding_runs WHERE " + _SCOPE, _owner(c, run)
            ).fetchone()
        if not row and not optional:
            raise ScopeDeniedError("Coding run unavailable")
        return dict(row or {})

    def events(self, c: WorkspaceContext, run: UUID, after: int = 0) -> list[dict[str, Any]]:
        with self.db.transaction(c) as conn:
            rows = conn.execute(
                "SELECT sequence,observation FROM coding_receipts WHERE workspace_id=%s AND principal_id=%s AND run_id=%s AND sequence>%s ORDER BY sequence LIMIT 128",
                (*_owner(c, run), after),
            ).fetchall()
        return [{"sequence": r["sequence"], **r["observation"]} for r in rows]

    def _recoverable(self, c: WorkspaceContext, row: dict[str, Any], job: dict[str, Any]) -> bool:
        state = row["checkpoint"]
        if not can_resume_edit(state, job):
            return False
        edit = state["edit"]
        if state.get("scope") != content_hash(row["binding"]) or not edit["key"].startswith(
            f"coding-{row['job_id']}-"
        ):
            return False
        last = self.events(c, row["id"], row["sequence"] - 1)
        if (
            len(last) != 1
            or last[0]["sequence"] != row["sequence"]
            or last[0]["stage"] != state["stage"]
            or last[0].get("intent") != content_hash(edit)
            or last[0].get("operation", {}).get("key") != edit["key"]
            or last[0]["operation"].get("kind") != "verify"
        ):
            return False
        if state.get("pending"):
            # A lost lease is not proof that an outstanding reservation is finished.
            with self.db.transaction(c) as conn:
                held = conn.execute(
                    "SELECT status FROM budget_reservations WHERE workspace_id=%s AND episode_id=%s AND reservation_key=%s",
                    (c.workspace_id, row["episode_id"], state["pending"]["key"]),
                ).fetchone()
            if not held or held["status"] != "settled":
                return False
        return True

    def inspect(self, c: WorkspaceContext, run: UUID) -> dict[str, Any]:
        row = self._row(c, run)
        job = self.jobs.inspect(c, row["job_id"])
        state = row["checkpoint"]
        binding = row["binding"]
        return {
            "id": str(run),
            "sequence": row["sequence"],
            "job": job["id"],
            "jobState": job["state"],
            "recoverable": self._recoverable(c, row, job),
            "error": job.get("error_code"),
            "pauseRequested": row["pause_requested"],
            "stage": state.get("stage", job["state"]),
            "binding": {
                k: v
                for k, v in binding.items()
                if k not in {"sandbox", "directory", "distribution", "request"}
            },
            "result": {
                k: state[k]
                for k in (
                    "turn",
                    "diff",
                    "baseline",
                    "reports",
                    "usage",
                    "elapsed_ms",
                    "question",
                    "pending",
                )
                if k in state
            },
            "events": [
                {
                    "sequence": x["sequence"],
                    "stage": x["stage"],
                    "tool": x.get("operation", {}).get("kind"),
                    "turn": x["turn"],
                }
                for x in self.events(c, run)
            ],
        }

    def control(
        self, c: WorkspaceContext, run: UUID, job: UUID, action: str, answer: str = ""
    ) -> dict[str, Any]:
        row = self._row(c, run)
        if job != row["job_id"]:
            raise RevisionConflictError("A newer attempt is already active")
        state = row["checkpoint"]
        current = self.jobs.inspect(c, job)
        status = current["state"]
        if action == "resume" and self._recoverable(c, row, current):
            state = {**state, "stage": "queued", "pending": None}
            self._enqueue(
                c,
                run,
                row["episode_id"],
                row["contract_revision_id"],
                row["binding"],
                row["sequence"],
                state,
                job,
            )
            return self.inspect(c, run)
        if action == "cancel" and status in {"queued", "running", "cancelling"}:
            self.jobs.cancel(c, job, f"coding-stop-{job}")
        elif action == "pause" and status in {"queued", "running"}:
            with self.db.transaction(c) as conn:
                conn.execute(
                    "UPDATE coding_runs SET pause_requested=true WHERE "
                    + _SCOPE
                    + " AND job_id=%s",
                    (*_owner(c, run), job),
                )
        elif (
            status == "succeeded"
            and state.get("stage") in {"question", "paused"}
            and action in {"resume", "answer", "cancel"}
        ):
            if action == "cancel":
                with self.db.transaction(c) as conn:
                    conn.execute(
                        "UPDATE coding_runs SET checkpoint=jsonb_set(checkpoint,'{stage}',to_jsonb('cancelled'::text)) WHERE "
                        + _SCOPE
                        + " AND job_id=%s",
                        (*_owner(c, run), job),
                    )
            else:
                if (state["stage"] == "question") != (action == "answer"):
                    raise InvalidInputError("Answer the pending question before resuming")
                if action == "answer":
                    state.update(answer=_text(answer, 400), question="")
                state["stage"] = "queued"
                self._enqueue(
                    c,
                    run,
                    row["episode_id"],
                    row["contract_revision_id"],
                    row["binding"],
                    row["sequence"],
                    state,
                    job,
                )
        else:
            raise StateMismatchError("Control is unavailable at this checkpoint")
        return self.inspect(c, run)

    def execute(self, c: WorkspaceContext, lease: JobLease, abort: Event) -> dict[str, Any]:
        from psycopg.types.json import Jsonb

        run = UUID(lease.input["run"])
        row = self._row(c, run)
        b = row["binding"]
        adapter = self.sandbox(c, UUID(b["repository"]))
        rule = self.policy.rule("ollama", b["model"], "coding")
        if (
            lease.owner_principal_id != c.principal_id
            or row["job_id"] != lease.job_id
            or lease.input["binding"] != content_hash(b)
            or lease.input["sequence"] != row["sequence"]
            or row["episode_id"] != lease.episode_id
            or row["contract_revision_id"] != lease.contract_revision_id
            or b["sandbox"] != adapter.sandbox.key
            or b["directory"] != adapter.directory
            or b["distribution"] != self.distribution
            or b["workspace"] != str(c.workspace_id)
            or b["pin"] != rule.ollama_manifest_sha256
            or b["tools"] != TOOLS_SHA
        ):
            raise ScopeDeniedError("Coding authority changed")

        def save(state: dict[str, Any], observation: dict[str, Any]) -> bool:
            with self.db.transaction(c) as conn:
                current = self.jobs._lease_row(conn, c, lease)
                if current["cancellation_requested"]:
                    from potbot.domain.errors import OperationCancelledError

                    raise OperationCancelledError("Coding was cancelled")
                updated = conn.execute(
                    "UPDATE coding_runs SET checkpoint=%s,sequence=sequence+1 WHERE "
                    + _SCOPE
                    + " AND job_id=%s RETURNING sequence,pause_requested",
                    (Jsonb(state), *_owner(c, run), lease.job_id),
                ).fetchone()
                if not updated:
                    raise RevisionConflictError("Coding attempt has changed")
                conn.execute(
                    "INSERT INTO coding_receipts(workspace_id,principal_id,run_id,sequence,job_id,observation) VALUES(%s,%s,%s,%s,%s,%s)",
                    (*_owner(c, run), updated["sequence"], lease.job_id, Jsonb(observation)),
                )
                return bool(updated["pause_requested"])

        history = self.events(c, run)
        if len(history) != row["sequence"] or any(
            e["sequence"] != i for i, e in enumerate(history, 1)
        ):
            raise StateMismatchError("Incomplete coding receipts")
        stage = CodingLoop(
            self.jobs,
            c,
            lease,
            abort,
            adapter,
            self.policy,
            b,
            row["checkpoint"],
            save,
            history,
            self.status_reader,
        ).run()
        return {
            "operation_id": str(run),
            "model": b["model"],
            "provider": "ollama",
            "finish_reason": stage,
        }
