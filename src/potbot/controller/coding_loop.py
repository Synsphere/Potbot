"""Bounded planning and verification over a pinned snapshot. No host command adapter."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from functools import partial
from threading import Event
from typing import Any, TypeVar, cast
from uuid import UUID, uuid5

from potbot.controller.budgets import BudgetLedger
from potbot.controller.coding_recovery import (
    Status,
    StatusReader,
    WatchOwner,
    passed_all,
    reconcile_edit,
    watch,
)
from potbot.controller.jobs import JobService
from potbot.domain.auth import WorkspaceContext
from potbot.domain.coding_actions import (
    EXAMPLES,
    MAX_TURNS,
    READS,
    Call,
    admit,
    read_batch,
    replace_text,
    text_files,
)
from potbot.domain.errors import (
    DomainError,
    InvalidInputError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.domain.jobs import JobLease
from potbot.domain.model_proposals import ControllerIdentity
from potbot.domain.serialization import content_hash
from potbot.models.coding_agent import compile_prompt, generate, task_scope
from potbot.models.envelopes import strict_json
from potbot.models.hosted_policy import HostedPolicy
from potbot.models.native_coding import NativeRoute, propose
from potbot.tools.coding_sandbox import CodingSandbox
from potbot.vibeflow import notify_event

_Result = TypeVar("_Result")


class CodingLoop:
    def __init__(
        self,
        jobs: JobService,
        context: WorkspaceContext,
        lease: JobLease,
        abort: Event,
        sandbox: CodingSandbox,
        policy: HostedPolicy,
        binding: dict[str, Any],
        state: dict[str, Any],
        save: Callable[[dict[str, Any], dict[str, Any]], bool],
        history: list[dict[str, Any]],
        status_reader: StatusReader | None = None,
        native_route: NativeRoute | None = None,
    ):
        self.context = context
        self.jobs = jobs
        self.lease = lease
        self.abort = abort
        self.sandbox = sandbox
        self.sandbox.authorized = lambda: (
            not self.abort.is_set() and not self.jobs.cancelled(self.context, self.lease)
        )
        self.policy = policy
        self.binding = binding
        self.state = state
        self.save = save
        self.history = history
        self.status_reader = status_reader
        self.native_route = native_route
        self.ledger = BudgetLedger(jobs.database)
        self.run_id = UUID(lease.input["run"])

    def guard(self) -> None:
        self.sandbox.confirm()

    def record(self, stage: str, **details: Any) -> bool:
        self.state["stage"] = stage
        event = {"stage": stage, "turn": self.state["turn"], **details}
        if stage in {"baseline", "observed", "question", "review"}:
            event.update(scope=self.state["scope"], changed=sorted(self.state["changes"]))
        if (
            stage in {"dispatch", "settled"}
            and details["operation"]["kind"] == "verify"
            and "edit" in self.state
        ):
            event["intent"] = content_hash(self.state["edit"])
        pause = self.save(self.state, event)
        self.history.append(event)
        return pause

    def call(self, kind: str, run: Callable[[], _Result], **pending: Any) -> _Result:
        self.guard()
        lease = self.lease
        model = kind == "model"
        request = (
            {"calls": 1, "tokens": 8192, "inference_ms": 300000}
            if model
            else {"tool_ms": 180000, "concurrency": 4}
        )
        key = f"coding-{lease.job_id}-{len(self.history)}"
        self.state["pending"] = {"key": key, "kind": kind, **pending}
        if kind == "verify" and "edit" in self.state:
            self.state["edit"]["key"] = key
        self.record("dispatch", operation=self.state["pending"])
        self.jobs.progress(self.context, lease, kind)
        receipt = self.ledger.reserve(self.context, lease.episode_id, request, key)
        started = time.monotonic()
        actual = {k: v for k, v in request.items() if k != "concurrency"}
        origin = "conservative_estimate"
        try:
            self.guard()
            result = run()
            if kind == "verify" and "edit" in self.state:
                self.state["edit"]["reports"] = result
            if model:
                _, usage = cast(tuple[str, dict[str, Any]], result)
                actual.update(
                    tokens=usage.get(
                        "total_tokens", usage["input_tokens"] + usage["output_tokens"]
                    ),
                    inference_ms=usage["inference_ms"],
                )
                origin = "provider_reported"
            return result
        finally:
            elapsed = int(1000 * (time.monotonic() - started))
            if not model:
                actual = {"tool_ms": elapsed}
                origin = "measured"
            self.ledger.settle(self.context, UUID(str(receipt["id"])), actual, origin)
            self.state["elapsed_ms"] += elapsed
            self.state["pending"] = None
            self.record(
                "settled", operation={"key": key, "kind": kind}, usage=actual, origin=origin
            )

    def run(self) -> str:
        b, s = self.binding, self.state
        if not s:
            s.update(
                turn=0,
                changes={},
                diff="",
                baseline=[],
                reports=[],
                usage=[],
                elapsed_ms=0,
                question="",
                answer="",
                pending=None,
            )
        scope = task_scope(b)
        if "edit" in s and "scope" not in s:
            raise StateMismatchError("Unbound edit")
        if s.setdefault("scope", scope) != scope:
            raise StateMismatchError("Coding checkpoint belongs to a different task")
        if s.get("pending"):
            raise StateMismatchError("Outstanding dispatch requires reconciliation")
        prior = self.history.copy()
        s.pop("watch", None)
        self.guard()
        self.jobs.mark_dispatched(self.context, self.lease)
        snapshot, dirty = self.call("snapshot", lambda: self.sandbox.capture(b["tracked"]))
        if (
            snapshot.content_digest != b["digest"]
            or snapshot.manifest["commit_id"] != b["revision"]
        ):
            self.record("stale_source")
            return "stale_source"
        files = text_files(snapshot)
        checks = b["checks"]

        def verify(changes: dict[str, str], diff: str, selected: list[str]) -> list[dict[str, Any]]:
            return self.call(
                "verify",
                lambda: self.sandbox.verify(snapshot, changes, diff, selected),
                patch=content_hash(diff),
                checks=selected,
            )

        def observe(owner: WatchOwner, remaining: float) -> tuple[Status, ...]:
            job = self.jobs.inspect(self.context, owner.job)
            if (
                job["owner_principal_id"] != str(owner.principal)
                or job["id"] != str(owner.job)
                or job["episode_id"] != str(self.lease.episode_id)
            ):
                raise ScopeDeniedError("Job ownership changed")
            return (Status(owner, "process", job["id"], job["state"]),)

        def read_items(batch: list[Call]) -> list[dict[str, Any]]:
            if any(c.tool == "watch_job" for c in batch):
                owner = WatchOwner(
                    self.context.workspace_id,
                    self.context.principal_id,
                    self.run_id,
                    self.lease.job_id,
                )
                s["watch"] = watch(
                    owner,
                    self.status_reader or observe,
                    self.guard,
                    self.abort,
                    s.get("watch", {}).get("statuses"),
                )
            return read_batch(
                batch,
                {**files, **s["changes"]},
                {
                    "revision": b["revision"],
                    "dirty": dirty,
                    "changed": list(s["changes"]),
                    "stage": "read",
                    "turn": s["turn"],
                    "watch": s.get("watch", {}),
                },
                self.history,
            )

        def reads(batch: list[Call]) -> list[dict[str, Any]]:
            return self.call(
                "read",
                lambda: read_items(batch),
                calls=[{"id": c.id, "tool": c.tool, "args": c.args} for c in batch],
            )

        if "edit" in s:
            edit = s["edit"]
            changes, diff = reconcile_edit(files, s, checks, prior)
            if "reports" in edit:
                reports = edit["reports"]
                method = "saved_result"
            else:
                if edit.get("retried"):
                    raise StateMismatchError("Verification retry already used")
                edit["retried"] = True
                reports = verify(changes, diff, checks)
                method = "fresh_candidate"
            self.guard()
            feedback = [{"id": edit["id"], "tool": "apply_patch", "result": reports}]
            s.update(changes=changes, diff=diff, focus=changes, reports=reports, feedback=feedback)
            s["last_edit"] = content_hash([edit["args"], changes])
            del s["edit"]
            if passed_all(reports, checks):
                self.record(
                    "review", results=feedback, diff_sha256=content_hash(diff), recovery=method
                )
                return "review"
            if self.record("observed", results=feedback, recovery=method):
                self.record("paused")
                return "paused"

        if not s["baseline"]:
            reports = verify({}, "", checks)
            words = set(re.findall(r"[a-zA-Z_]\w{2,}", b["goal"].lower()))
            ranking = sorted(
                files,
                key=lambda n: (
                    n not in b["editable"],
                    -sum(w in n.lower() or w in files[n].lower() for w in words),
                    n,
                ),
            )
            initial = reads(
                [
                    Call("tree", "list_files", {}),
                    Call("source", "read_files", {"paths": ranking[:4], "start": 1, "count": 60}),
                    Call("symbols", "search_codebase", {"query": "def ", "regex": False}),
                ]
            )
            s.update(baseline=reports, reports=reports, focus=initial[1]["result"]["files"])
            if self.record("baseline", checks=reports, results=initial):
                self.record("paused")
                return "paused"
        elif self.record("resumed"):
            self.record("paused")
            return "paused"
        while s["turn"] < MAX_TURNS:
            self.guard()
            allowed = tuple(k for k in EXAMPLES if k != "run_commands" or "syntax" in checks)
            step = "initial" if not s["turn"] else "followup"
            trial = b.get("trial")
            history = self.history
            if trial is not None:
                spec = trial[step]
                if (
                    trial["model"] != b["model"]
                    or trial["pin"] != b["pin"]
                    or self.native_route is not None
                    or not spec["tools"]
                    or not set(spec["tools"]) <= set(allowed)
                ):
                    raise ScopeDeniedError("Coding comparison scope changed")
                allowed = tuple(spec["tools"])
                if not spec["history"]:
                    history = []
            prompt = compile_prompt(
                b, s, allowed, history=history, max_bytes=self.policy.max_prompt_bytes
            )
            identity = ControllerIdentity(
                self.lease.episode_id,
                self.lease.contract_revision_id,
                uuid5(self.run_id, content_hash(prompt)),
                uuid5(self.run_id, b["digest"]),
                uuid5(self.run_id, b["sandbox"]),
                uuid5(self.run_id, str(s["turn"])),
            )
            local = partial(generate, self.policy, b, prompt, self.abort.is_set)
            dispatch: Callable[[], tuple[str, dict[str, Any]]] = local
            if self.native_route is not None:
                dispatch = partial(
                    propose,
                    self.native_route,
                    self.policy,
                    b,
                    s,
                    prompt,
                    identity,
                    allowed,
                    self.abort.is_set,
                    local,
                )
            else:
                s.pop("native_calls", None)
            raw, usage = self.call(
                "model",
                dispatch,
                identity=identity.to_dict(),
            )
            s["turn"] += 1
            if trial is not None:
                usage = dict(usage, step=step, variant=content_hash(spec))
                if "deployment" in usage:
                    usage["deployment_sha256"] = content_hash([str(self.run_id), s["turn"], usage])
            s["usage"].append(usage)
            self.guard()
            pause = self.record("proposed", usage=usage)
            if trial is None:
                notify_event(
                    "inference.completed"
                    if usage["reason"] == "stop" and raw.strip()
                    else "inference.incomplete"
                )
            try:
                if usage["reason"] != "stop" or not raw.strip():
                    raise InvalidInputError("Incomplete response. Return one short JSON action")
                batch = admit(strict_json(raw), identity, allowed)
                first = batch[0]
                tool, args = first.tool, first.args
                if tool in READS:
                    feedback = reads(batch)
                    for item in feedback:
                        if item.get("error") == "timeout":
                            item["paths"] = sorted(files)[:8]
                        elif item.get("tool") == "read_files" and "result" in item:
                            s["focus"] = item["result"]["files"]
                elif tool == "ask_question":
                    if not args["question"].strip() or len(args["question"]) > 500:
                        raise InvalidInputError("Ask one short question")
                    s["question"] = args["question"]
                    self.record("question", id=first.id, question=s["question"])
                    return "question"
                else:
                    changes, diff = s["changes"], s["diff"]
                    selected = checks
                    if tool == "apply_patch":
                        try:
                            if s.get("last_edit") == content_hash([args, changes]):
                                raise InvalidInputError(
                                    "Edit already applied. Inspect the current candidate."
                                )
                            changes, diff = replace_text(files, changes, args)
                        except InvalidInputError:
                            # No fuzzy edits. Supply the exact current candidate on the next turn.
                            path = args["path"]
                            latest = reads(
                                [
                                    Call(
                                        first.id,
                                        "read_files",
                                        {"paths": [path], "start": 1, "count": 60},
                                    )
                                ]
                            )
                            s["focus"] = latest[0]["result"]["files"]
                            raise
                        s["edit"] = {
                            "id": first.id,
                            "args": args,
                            "before": content_hash([s["changes"], s["diff"]]),
                            "patch": content_hash(diff),
                            "checks": checks,
                        }
                    if tool == "run_commands":
                        if args["command"] not in checks:
                            raise ScopeDeniedError("Choose a named check from the contract")
                        selected = [args["command"]]
                    if tool == "complete" and not diff:
                        raise InvalidInputError("Supply a patch before completion")
                    reports = verify(changes, diff, selected)
                    if s.pop("edit", None) is not None:
                        s["last_edit"] = content_hash([args, changes])
                    feedback = [{"id": first.id, "tool": tool, "result": reports}]
                    s.update(changes=changes, diff=diff, reports=reports)
                    if changes:
                        s["focus"] = changes
                    if diff and selected == checks and passed_all(reports, checks):
                        self.guard()
                        self.record("review", results=feedback, diff_sha256=content_hash(diff))
                        return "review"
            except ScopeDeniedError as error:
                s.pop("edit", None)
                self.guard()
                feedback = [{"error": error.code.value, "recovery": error.message}]
            except InvalidInputError as error:
                s.pop("edit", None)
                feedback = [{"error": error.code.value, "recovery": error.message}]
            except DomainError as error:
                if error.code.value != "schema_violation":
                    raise
                feedback = [
                    {"error": error.code.value, "recovery": "Return a single valid JSON action"}
                ]
            self.guard()
            native = s.get("native_calls")
            if (
                native
                and len(feedback) == 1
                and "id" not in feedback[0]
                and len(native["calls"]) == 1
            ):
                row = native["calls"][0]
                feedback[0].update(id=row["local"], tool=row["name"])
            s["feedback"] = feedback
            if self.record("observed", results=feedback) or pause:
                self.record("paused")
                return "paused"
        self.record("exhausted")
        return "exhausted"
