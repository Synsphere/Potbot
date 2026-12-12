"""Native controls for the same checked research runs shown in Home."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import Any, Literal
from urllib.parse import urlencode
from uuid import uuid4

from potbot.controller.reasoning_step_selection import workflow_identity
from potbot.controller.routed_reasoning_evidence import citation_selection
from potbot.desktop_benchmark_review import BenchmarkPage, benchmark_dialog
from potbot.desktop_settings_client import (
    MAX_RESPONSE,
    NativeConnection,
    NativeSettingsError,
    Transport,
    _choice,
    _date,
    _hash,
    _integer,
    _json,
    _object,
    _rows,
    _text,
    _token,
    _uuid,
    http_transport,
    load_native_clients,
)
from potbot.desktop_state import WEB_UI_URL
from potbot.domain.benchmark_review import REVIEW_LIMIT, BenchmarkReview
from potbot.domain.serialization import canonical_json, content_hash
from potbot.research.desktop_sources import (
    RESEARCH_RESPONSE_LIMIT,
    RetainedResearchSources,
    browse_retained_citation,
)

ROLES = ("hypothesis_generator", "critic", "synthesizer")
STAGE_LABELS = ("Generate hypotheses", "Critique hypotheses", "Synthesize answer")
MAX_REASONING_PLAN = 32_768
STATES = ("active", "completed", "blocked", "interrupted")
HISTORY_LIMIT = 20
HISTORY_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}\+00:00")
TOKEN_LIMIT = {
    "retry_available": "The stage reached its output token limit. A shorter retry is available.",
    "retry_in_progress": "This stage is using a shorter prompt under the same limits.",
    "retry_exhausted": "The shorter retry also reached its output token limit.",
}
SELECTION_REASONS = {
    "declared_order": "Reviewed route order",
    "comparison_trial": "Comparison trial",
    "verified_alternative": "Verified alternative",
    "no_new_comparison": "No new comparison",
    "repeated_input_trial": "Repeated-input trial",
    "lower_verified_cost": "Lower verified cost",
    "lower_reported_tokens": "Fewer reported tokens",
    "signed_protected_study": "Signed protected study",
}
CONTEXT_PROFILES = {
    "research_subjects_v1": "Subject-linked research context",
    "checked_step_feedback_v1": "Checked-step feedback",
    "checked_facts_only_v1": "Checked facts only",
    "checked_facts_prepared_v1": "Prepared facts",
    "evidence_first_branches_v1": "Evidence-first research",
}
COMPARISON_METRICS = {
    "provider_tokens": "provider-reported tokens",
    "money_microunits": "money microunits",
}
ASSESSMENTS = {
    "verified_against_frozen_records": "Verified against frozen records",
    "not_evaluated": "Semantic correctness has not been evaluated",
}


@dataclass(frozen=True)
class ResearchStage:
    model: str
    reason: str
    candidates: tuple[tuple[str, str], ...]
    receipt: tuple[str, str] | None
    preferred: tuple[str, str] | None = None
    study_sha256: str | None = None
    model_history: tuple[ResearchModelHistory, ...] = ()
    comparison: ResearchModelComparison | None = None
    verification_focus: str | None = None


@dataclass(frozen=True)
class ResearchPerformance:
    attempts: int
    tasks: int
    adopted: int
    completed_workflows: int
    fact_passes: int
    fact_failures: int
    reviewed_acceptable: int
    reviewed_regression: int
    reviewed_inconclusive: int


@dataclass(frozen=True)
class ResearchModelHistory:
    model: str
    status: str
    context_profile: str | None
    performance: ResearchPerformance | None
    graded_tasks: tuple[int, int] | None


@dataclass(frozen=True)
class ResearchModelComparison:
    metric: str
    matched_inputs: int
    first_total: int
    selected_total: int


@dataclass(frozen=True)
class ResearchHistoryItem:
    run_id: str
    created_at: str
    state: str
    stage_index: int


@dataclass(frozen=True)
class ResearchHistory:
    items: tuple[ResearchHistoryItem, ...]
    next_before: str | None


@dataclass(frozen=True)
class ResearchRun:
    workspace_id: str
    run_id: str
    state: str
    stage_index: int
    stages: tuple[ResearchStage, ...]
    token_limit: str | None
    error_code: str | None
    answer: str | None
    assessment: str | None
    principal_id: str
    decision_id: str | None = None
    check_job_id: str | None = None
    job_id: str | None = None
    guidance: tuple[str, ...] = ()

    @property
    def can_advance(self) -> bool:
        return self.state == "active" and self.token_limit != "retry_exhausted"

    @property
    def can_interrupt(self) -> bool:
        return self.state == "active"

    @property
    def can_guide(self) -> bool:
        return (
            self.state == "active"
            and self.stage_index in (1, 2)
            and not any((self.decision_id, self.check_job_id, self.job_id, self.guidance))
        )

    @property
    def workbench_url(self) -> str:
        query = urlencode({"workspace": self.workspace_id, "run": self.run_id})
        return f"{WEB_UI_URL}/checked-reasoning?{query}"


def _receipt(value: Any) -> tuple[str, str]:
    row = _object(value)
    return _uuid(row["decision_id"]), _hash(row["output_sha256"])


def _guidance(value: Any) -> tuple[str, ...]:
    if (
        not isinstance(value, (list, tuple))
        or not 1 <= len(value) <= 4
        or any(
            not isinstance(item, str)
            or not item.isprintable()
            or item.strip() != item
            or not 1 <= len(item.encode()) <= 256
            for item in value
        )
        or len(set(value)) != len(value)
    ):
        raise ValueError
    return tuple(value)


def _history_count(value: Any) -> int:
    result = _integer(value)
    if result > 32:
        raise ValueError
    return result


def _performance(row: dict[str, Any]) -> ResearchPerformance | None:
    # Older checkpoints may contain only a model label. Missing observations
    # are not equivalent to zero graded attempts.
    fields = ResearchPerformance.__dataclass_fields__
    if not any(key in row for key in fields):
        return None
    result = ResearchPerformance(**{key: _history_count(row[key]) for key in fields})
    if (
        result.tasks > result.attempts
        or result.completed_workflows > result.adopted
        or result.adopted > result.attempts
        or result.fact_passes + result.fact_failures > result.attempts
        or result.reviewed_acceptable + result.reviewed_regression + result.reviewed_inconclusive
        > result.attempts
    ):
        raise ValueError
    return result


def _stage(history: Any, choice: Any, role: str, receipt: tuple[str, str] | None) -> ResearchStage:
    model = reason = ""
    preferred: tuple[str, str] | None = None
    study = focus = None
    performance = None
    history_policy = None
    observed: dict[str, ResearchPerformance] = {}
    if history is not None:
        row = _object(history)
        if row["step"] != role:
            raise ValueError
        model = _text(row["model"], 512)
        performance = _performance(row)
        history_policy = _uuid(row["policy_id"]) if "policy_id" in row else None
        if row.get("verification_focus") is not None:
            if (
                role != "synthesizer"
                or row.get("review_current") is not True
                or not (performance and performance.fact_failures)
            ):
                raise ValueError
            focus = _choice(row["verification_focus"], ("counts", "minimum_cost"))
        alternatives = row.get("alternatives", [])
        if not isinstance(alternatives, list) or len(alternatives) > 2:
            raise ValueError
        for entry in alternatives:
            other = _object(entry)
            identity = _uuid(other["policy_id"])
            measure = _performance(other)
            if identity == history_policy or identity in observed or measure is None:
                raise ValueError
            observed[identity] = measure
    candidates: list[tuple[str, str]] = []
    model_history: list[ResearchModelHistory] = []
    comparison = None
    if choice is not None:
        row = _object(choice)
        selected = _uuid(row["selected_policy_id"])
        options = row["candidates"]
        if not isinstance(options, list) or not 2 <= len(options) <= 3:
            raise ValueError
        seen = set()
        available = []
        descriptions = []
        selected_model = ""
        for option in options:
            candidate = _object(option)
            identity = _uuid(candidate["policy_id"])
            name = _text(candidate["model"], 512)
            status = _choice(candidate["status"], ("available", "held", "canary_only"))
            profile = (
                _choice(candidate["context_profile"], CONTEXT_PROFILES)
                if "context_profile" in candidate
                else None
            )
            if identity in seen:
                raise ValueError
            seen.add(identity)
            descriptions.append((identity, name, status, profile))
            if status == "available":
                available.append(identity)
            if preferred is None:
                # The backend retains these candidates in original plan order,
                # even when it selects a later available alternative.
                preferred = (name, status)
            if identity == selected and status == "available":
                selected_model = name
            elif identity != selected:
                candidates.append((name, status))
        if not selected_model:
            raise ValueError
        if (
            observed.keys() - (seen - {selected})
            or (history_policy and history_policy != selected)
            or (performance is not None and model != selected_model)
        ):
            raise ValueError
        model = selected_model
        tasks: dict[str, tuple[int, int]] = {}
        if "learning" in row:
            learning = _object(row["learning"])
            reason = _choice(learning["reason"], SELECTION_REASONS)
            if reason == "signed_protected_study":
                study = _hash(_object(learning["protected_study"])["study_sha256"])
            if "tasks" in learning:
                grades = _object(learning["tasks"])
                if grades.keys() != set(available):
                    raise ValueError
                for policy, value in grades.items():
                    grade = _object(value)
                    tasks[policy] = (
                        _history_count(grade["passed"]),
                        _history_count(grade["failed"]),
                    )
                if sum(passed + failed for passed, failed in tasks.values()) > 32:
                    raise ValueError
            if reason in ("lower_verified_cost", "lower_reported_tokens"):
                pair = _object(learning["usage_comparison"])
                metric = (
                    "money_microunits" if reason == "lower_verified_cost" else "provider_tokens"
                )
                matched = _history_count(pair["matched_inputs"])
                first, last = _integer(pair["first_total"]), _integer(pair["selected_total"])
                baseline = available[0]
                if (
                    pair["metric"] != metric
                    or selected == baseline
                    or not 2 <= matched <= first
                    or first <= last
                    or not tasks
                    or matched > min(tasks[baseline][0], tasks[selected][0])
                    or tasks[baseline][1]
                    or tasks[selected][1]
                ):
                    raise ValueError
                comparison = ResearchModelComparison(metric, matched, first, last)
        for policy, name, status, profile in descriptions:
            model_history.append(
                ResearchModelHistory(
                    name,
                    "selected" if policy == selected else status,
                    profile,
                    performance if policy == selected else observed.get(policy),
                    tasks.get(policy),
                )
            )
    elif performance is not None:
        model_history.append(ResearchModelHistory(model, "selected", None, performance, None))
    return ResearchStage(
        model,
        reason,
        tuple(candidates),
        receipt,
        preferred,
        study,
        tuple(model_history),
        comparison,
        focus,
    )


@dataclass(frozen=True)
class ReviewedResearchPlan:
    name: str
    raw: bytes


def _validate_plan(raw: bytes) -> None:
    if not 2 <= len(raw) <= MAX_REASONING_PLAN:
        raise ValueError
    plan = _object(_json(raw))
    required = {"task", "constraints", "evidence", "stages"}
    if (
        not required
        <= plan.keys()
        <= required | {"answer_check", "evidence_citations", "workflow_step"}
    ):
        raise ValueError
    if "workflow_step" in plan:
        workflow_identity(plan["workflow_step"])
    if "evidence_citations" in plan:
        citation_selection(plan["evidence_citations"])
    stages = plan["stages"]
    if not isinstance(stages, list) or len(stages) != len(ROLES):
        raise ValueError
    for role, value in zip(ROLES, stages, strict=True):
        stage = _object(value)
        if stage["role"] != role or stage.keys() - {"role", "policy_id", "request", "fallbacks"}:
            raise ValueError
        _uuid(stage["policy_id"])
        _object(stage["request"])
        if "fallbacks" in stage:
            fallbacks = stage["fallbacks"]
            if not isinstance(fallbacks, list) or not 1 <= len(fallbacks) <= 2:
                raise ValueError
            for value in fallbacks:
                option = _object(value)
                if option.keys() != {"policy_id", "request"}:
                    raise ValueError
                _uuid(option["policy_id"])
                _object(option["request"])


def load_research_plan(path: Path) -> ReviewedResearchPlan:
    try:
        with path.open("rb") as source:
            raw = source.read(MAX_REASONING_PLAN + 1)
        _validate_plan(raw)
        return ReviewedResearchPlan(path.name, raw)
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        raise NativeSettingsError("plan") from None


def plan_with_citations(plan: ReviewedResearchPlan, text: str) -> ReviewedResearchPlan:
    """Create a new review draft from exact citation specs; this performs no I/O."""
    try:
        raw = text.encode("utf-8")
        if not 1 <= len(raw) <= 8192:
            raise ValueError
        selection = citation_selection(_json(raw))
        draft = _object(_json(plan.raw)) | {"evidence_citations": selection}
        updated = canonical_json(draft).encode("utf-8")
        _validate_plan(updated)
        return ReviewedResearchPlan(plan.name, updated)
    except (KeyError, TypeError, ValueError, RecursionError):
        raise NativeSettingsError("citations") from None


class CheckedResearchClient:
    """Use the installed workspace identity and owner-scoped Home routes."""

    def __init__(self, connection: NativeConnection, transport: Transport = http_transport) -> None:
        if connection.principal_id is None:
            raise NativeSettingsError("configuration")
        self.connection = connection
        self.principal = connection.principal_id
        self.transport = transport

    def _request(
        self,
        path: str,
        body: bytes | None = None,
        *,
        setup: bool = False,
        response_limit: int = MAX_RESPONSE,
    ) -> dict[str, Any]:
        headers = {
            "Authorization": "Bearer " + self.connection.token,
            "Accept": "application/json",
            "X-Potbot-Workspace": self.connection.workspace_id,
            "X-Potbot-Expected-Principal": self.principal,
        }
        if body is not None:
            headers.update({"Origin": self.connection.origin, "Content-Type": "application/json"})
        if setup:
            try:
                headers["X-Potbot-Setup-Token"] = _token(self.connection.setup())
            except Exception:
                raise NativeSettingsError("setup") from None
        transport = self.transport
        if transport is http_transport and response_limit != MAX_RESPONSE:
            transport = partial(http_transport, response_limit=response_limit, timeout=30)
        status, raw = transport(
            "GET" if body is None else "POST", self.connection.base + path, headers, body
        )
        if status != 200:
            if status == 400 and body is not None:
                raise NativeSettingsError("rejected")
            if status == 409:
                raise NativeSettingsError("conflict")
            raise NativeSettingsError("scope" if status in {401, 403, 404} else "unavailable")
        return _object(_json(raw, response_limit=response_limit))

    def sources(self, episode: str) -> RetainedResearchSources:
        return RetainedResearchSources(
            lambda path, body: self._request(path, body, response_limit=RESEARCH_RESPONSE_LIMIT),
            self.connection.workspace_id,
            self.principal,
            episode,
        )

    def read(self, run_id: str) -> ResearchRun:
        return self._checkpoint(run_id)

    def benchmarks(self) -> BenchmarkPage:
        page = self._request("/v1/ui/checked-reasoning/benchmarks")
        try:
            if (page["workspace_id"], page["principal_id"]) != (
                self.connection.workspace_id,
                self.principal,
            ):
                raise NativeSettingsError("scope")
            items = tuple(BenchmarkReview(**row) for row in _rows(page["items"], REVIEW_LIMIT))
            omitted = _integer(page["omitted"])
            if len(items) + omitted > REVIEW_LIMIT or len(
                {item.request_id for item in items}
            ) != len(items):
                raise ValueError
            return BenchmarkPage(items, omitted)
        except (TypeError, KeyError, ValueError, OverflowError):
            raise NativeSettingsError("invalid_response") from None

    def history(self, before: str | None = None) -> ResearchHistory:
        try:
            query = "" if before is None else "?" + urlencode({"before": _uuid(before)})
        except ValueError:
            raise NativeSettingsError("run_id") from None
        try:
            page = self._request("/v1/ui/checked-reasoning/history" + query)
            if (page["workspace_id"], page["principal_id"]) != (
                self.connection.workspace_id,
                self.principal,
            ):
                raise NativeSettingsError("scope")
            values = page["items"]
            if not isinstance(values, list) or len(values) > HISTORY_LIMIT:
                raise ValueError
            items: list[ResearchHistoryItem] = []
            seen = {before}
            for value in values:
                row = _object(value)
                identity = _uuid(row["run_id"])
                created = _date(row["created_at"])
                stage = row["stage_index"]
                state = _choice(row["state"], STATES)
                if (
                    identity in seen
                    or HISTORY_DATE.fullmatch(created) is None
                    or (items and (created, identity) >= (items[-1].created_at, items[-1].run_id))
                    or type(stage) is not int
                    or not 0 <= stage <= len(ROLES)
                    or (state == "completed") != (stage == len(ROLES))
                ):
                    raise ValueError
                items.append(ResearchHistoryItem(identity, created, state, stage))
                seen.add(identity)
            following = page["next_before"]
            if following is not None and (
                len(items) != HISTORY_LIMIT or _uuid(following) != items[-1].run_id
            ):
                raise ValueError
            return ResearchHistory(tuple(items), following)
        except (KeyError, TypeError, ValueError, RecursionError):
            raise NativeSettingsError("invalid_response") from None

    def start(self, run_id: str, plan: ReviewedResearchPlan) -> ResearchRun:
        try:
            _validate_plan(plan.raw)
        except (KeyError, TypeError, ValueError, RecursionError):
            raise NativeSettingsError("plan") from None
        return self._checkpoint(run_id, "start", b'{"confirm":true,"plan":' + plan.raw + b"}")

    def advance(self, run: ResearchRun) -> ResearchRun:
        self._require_owner(run)
        if not run.can_advance:
            raise NativeSettingsError("conflict")
        body = json.dumps({"confirm": True, "expected_stage": run.stage_index}).encode()
        return self._checkpoint(run.run_id, "advance", body)

    def interrupt(self, run: ResearchRun) -> ResearchRun:
        self._require_owner(run)
        if not run.can_interrupt:
            raise NativeSettingsError("conflict")
        return self._checkpoint(run.run_id, "interrupt", b'{"confirm":true}')

    def guide(self, run: ResearchRun, constraints: tuple[str, ...]) -> ResearchRun:
        self._require_owner(run)
        if not run.can_guide:
            raise NativeSettingsError("conflict")
        try:
            constraints = _guidance(constraints)
        except ValueError:
            raise NativeSettingsError("guidance") from None
        body = canonical_json(
            {"confirm": True, "expected_stage": run.stage_index, "constraints": constraints}
        ).encode()
        observed = self._checkpoint(run.run_id, "guide", body)
        if observed.stage_index <= run.stage_index and observed.guidance != constraints:
            raise NativeSettingsError("invalid_response")
        return observed

    def _require_owner(self, run: ResearchRun) -> None:
        if run.workspace_id != self.connection.workspace_id or run.principal_id != self.principal:
            raise NativeSettingsError("scope")

    def _checkpoint(
        self,
        run_id: str,
        action: Literal["start", "advance", "interrupt", "guide"] | None = None,
        body: bytes | None = None,
    ) -> ResearchRun:
        try:
            identity = _uuid(run_id)
        except ValueError:
            raise NativeSettingsError("run_id") from None
        path = f"/v1/ui/checked-reasoning/{identity}"
        try:
            command = path if action is None else f"{path}/{action}"
            status = self._request(command, body, setup=action == "advance")
            state = _choice(status["state"], STATES)
            index = status["stage_index"]
            phases = (*ROLES, None)
            if (
                status["run_id"] != identity
                or type(index) is not int
                or not 0 <= index < len(phases)
                or (state == "completed") != (index == len(ROLES))
                or status["phase"] != phases[index]
                or (action == "interrupt" and state == "active")
            ):
                raise ValueError
            decision, check_job, job = (
                _uuid(value) if (value := status[key]) is not None else None
                for key in ("decision_id", "check_job_id", "job_id")
            )
            completed = status["completed"]
            if not isinstance(completed, list) or len(completed) != index:
                raise ValueError
            receipts = tuple(_receipt(row) for row in completed)
            token_limit = (
                _choice(status["token_limit"], TOKEN_LIMIT) if "token_limit" in status else None
            )
            if token_limit and state != "active":
                raise ValueError
            guidance = (
                _guidance(status["operator_constraints"])
                if "operator_constraints" in status
                else ()
            )
            if guidance and index not in (1, 2):
                raise ValueError
            error = status["error_code"]
            if error is not None and not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", _text(error, 80)):
                raise ValueError
            history = status.get("step_history", [None] * len(ROLES))
            if not isinstance(history, list) or len(history) != len(ROLES):
                raise ValueError
            choices = _object(status.get("model_choices", {}))
            if choices.keys() - set(ROLES):
                raise ValueError
            stages = tuple(
                _stage(history[i], choices.get(role), role, receipts[i] if i < index else None)
                for i, role in enumerate(ROLES)
            )
            answer = assessment = None
            if state == "completed":
                result = self._request(path + "/result")
                answer = result["text"]
                if (
                    result["schema"] != "potbot.checked-reasoning-result/1"
                    or result["role"] != "synthesizer"
                    or result["role_contract_valid"] is not True
                    or not isinstance(answer, str)
                    or not 0 < len(answer.encode()) <= 65536
                    or _receipt(result) != receipts[-1]
                    or content_hash(answer) != receipts[-1][1]
                ):
                    raise ValueError
                assessment = _choice(result["semantic_correctness"], ASSESSMENTS)
            return ResearchRun(
                self.connection.workspace_id,
                identity,
                state,
                index,
                stages,
                token_limit,
                error,
                answer,
                assessment,
                self.principal,
                decision,
                check_job,
                job,
                guidance,
            )
        except (KeyError, TypeError, ValueError, RecursionError):
            raise NativeSettingsError("invalid_response") from None


def load_local_research_client() -> CheckedResearchClient:
    for client in load_native_clients():
        if client.connection.principal_id is not None:
            return CheckedResearchClient(client.connection, client.transport)
    raise NativeSettingsError("configuration")


def create_checked_research_widget(
    parent: Any = None,
    *,
    read: Callable[[str], ResearchRun] | None = None,
    client_loader: Callable[[], CheckedResearchClient] = load_local_research_client,
) -> Any:
    """Read and advance an owned investigation without blocking the Qt event loop."""
    from PySide6.QtCore import Qt, QTimer, QUrl
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import (
        QComboBox,
        QDialog,
        QDialogButtonBox,
        QFileDialog,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QMessageBox,
        QPlainTextEdit,
        QPushButton,
        QSizePolicy,
        QTreeWidget,
        QTreeWidgetItem,
        QVBoxLayout,
        QWidget,
    )

    results: SimpleQueue[
        tuple[
            str,
            str,
            ResearchRun | ReviewedResearchPlan | ResearchHistory | BenchmarkPage | None,
            str,
        ]
    ] = SimpleQueue()
    pending_messages = {
        "load": "Reading the selected research plan…",
        "inspect": "Reading Home research…",
        "start": "Starting the reviewed run…",
        "advance": "Advancing the checked stage…",
        "interrupt": "Requesting interruption…",
        "history": "Reading saved runs…",
        "benchmarks": "Loading benchmark evidence…",
        "guide": "Saving stage guidance…",
    }
    errors = {
        "run_id": "Enter a valid run ID.",
        "scope": "This run is unavailable in the local workspace.",
        "configuration": "The local Home workspace is not configured.",
        "plan": "Choose an unambiguous UTF-8 JSON plan of up to 32 KiB with three ordered stages.",
        "guidance": "Enter one to four distinct lines of up to 256 UTF-8 bytes each.",
        "setup": "Local operator approval to advance research is unavailable.",
        "rejected": "Home rejected the research command. Review the selected plan or inspect the run.",
        "invalid_response": "Home returned inconsistent run evidence. Refresh to inspect again.",
    }

    class CheckedResearchWidget(QWidget):  # type: ignore[misc, unused-ignore]
        def __init__(self) -> None:
            super().__init__(parent)
            self.setObjectName("nativeCheckedResearch")
            self.run: ResearchRun | None = None
            self.plan: ReviewedResearchPlan | None = None
            self.unconfirmed: set[str] = set()
            self.history_page: ResearchHistory | None = None
            layout = QVBoxLayout(self)
            heading = QLabel("Checked research")
            heading.setObjectName("workspaceTitle")
            layout.addWidget(heading)

            toolbar = QHBoxLayout()
            run_label = QLabel("Run ID")
            self.run_id = QLineEdit()
            self.run_id.setObjectName("checkedResearchRunId")
            self.run_id.setMaxLength(36)
            run_label.setBuddy(self.run_id)
            self.new_id = QPushButton("New ID")
            self.new_id.setAccessibleName("Generate new run ID")
            self.inspect = QPushButton("Inspect run")
            self.inspect.setObjectName("inspectCheckedResearch")
            self.open_web = QPushButton("Open in web workbench")
            self.open_web.setEnabled(False)
            toolbar.addWidget(run_label)
            toolbar.addWidget(self.run_id, 1)
            toolbar.addWidget(self.new_id)
            toolbar.addWidget(self.inspect)
            toolbar.addWidget(self.open_web)
            layout.addLayout(toolbar)

            history = QHBoxLayout()
            self.history_runs = QComboBox()
            self.history_runs.setAccessibleName("Saved checked-research runs")
            self.history_runs.setMinimumContentsLength(14)
            self.history_runs.setSizeAdjustPolicy(
                QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
            )
            self.history_load = QPushButton("Load history")
            self.history_load.setObjectName("loadCheckedResearchHistory")
            self.history_older = QPushButton("Older runs")
            self.history_open = QPushButton("Inspect selected run")
            history.addWidget(self.history_load)
            history.addWidget(self.history_runs, 1)
            history.addWidget(self.history_older)
            history.addWidget(self.history_open)
            self.benchmarks = QPushButton("Benchmark reviews…")
            history.addWidget(self.benchmarks)
            layout.addLayout(history)
            self.history_notice = QLabel()
            self.history_notice.setTextFormat(Qt.TextFormat.PlainText)
            self.history_notice.setWordWrap(True)
            layout.addWidget(self.history_notice)

            actions = QHBoxLayout()
            self.load_plan = QPushButton("Load plan…")
            self.load_plan.setObjectName("loadCheckedResearchPlan")
            self.citations = QPushButton("Edit citations…")
            self.citations.setObjectName("editCheckedResearchCitations")
            self.source_browser = QPushButton("Browse sources…")
            self.source_browser.setObjectName("browseCheckedResearchSources")
            self.plan_name = QLabel()
            self.plan_name.setTextFormat(Qt.TextFormat.PlainText)
            self.plan_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            self.start_button = QPushButton("Start run")
            self.start_button.setObjectName("startCheckedResearch")
            self.advance_button = QPushButton("Advance stage")
            self.advance_button.setObjectName("advanceCheckedResearch")
            self.interrupt_button = QPushButton("Interrupt run")
            self.interrupt_button.setObjectName("interruptCheckedResearch")
            actions.addWidget(self.load_plan)
            actions.addWidget(self.citations)
            actions.addWidget(self.source_browser)
            actions.addWidget(self.plan_name, 1)
            actions.addWidget(self.start_button)
            actions.addWidget(self.advance_button)
            actions.addWidget(self.interrupt_button)
            layout.addLayout(actions)

            self.notice = QLabel()
            self.notice.setObjectName("checkedResearchStatus")
            self.notice.setTextFormat(Qt.TextFormat.PlainText)
            self.notice.setWordWrap(True)
            layout.addWidget(self.notice)

            self.guidance_editor = QPlainTextEdit()
            self.guidance_editor.setPlaceholderText("One constraint per line, up to four.")
            self.guidance_editor.setAccessibleName("Stage guidance")
            self.guidance_editor.setFixedHeight(72)
            self.guide_button = QPushButton("Save stage guidance")
            self.guide_button.setObjectName("saveCheckedResearchGuidance")
            layout.addWidget(self.guidance_editor)
            layout.addWidget(self.guide_button)

            self.stages = QTreeWidget()
            self.stages.setObjectName("checkedResearchStages")
            self.stages.setHeaderLabels(["Stage", "Status", "Model"])
            self.stages.setColumnWidth(0, 220)
            self.stages.setColumnWidth(1, 110)
            self.stages.setAlternatingRowColors(True)
            layout.addWidget(self.stages, 1)
            self.answer_label = QLabel()
            layout.addWidget(self.answer_label)
            self.answer = QPlainTextEdit()
            self.answer.setObjectName("checkedResearchAnswer")
            self.answer.setAccessibleName("Original checked result")
            self.answer.setReadOnly(True)
            layout.addWidget(self.answer, 1)

            self.timer = QTimer(self)
            self.timer.setInterval(50)
            self.timer.timeout.connect(self._finish)
            self.new_id.clicked.connect(lambda: self.run_id.setText(str(uuid4())))
            self.load_plan.clicked.connect(self._load_plan)
            self.citations.clicked.connect(self._edit_citations)
            self.source_browser.clicked.connect(self._browse_sources)
            self.start_button.clicked.connect(self._start_run)
            self.advance_button.clicked.connect(self._advance)
            self.interrupt_button.clicked.connect(self._interrupt)
            self.guidance_editor.textChanged.connect(self._controls)
            self.guide_button.clicked.connect(self._save_guidance)
            self.inspect.clicked.connect(self._inspect)
            self.history_load.clicked.connect(lambda: self._load_history())
            self.history_older.clicked.connect(self._older_runs)
            self.history_open.clicked.connect(self._open_saved_run)
            self.benchmarks.clicked.connect(
                lambda: self._dispatch("benchmarks", lambda: client_loader().benchmarks())
            )
            self.run_id.returnPressed.connect(self._inspect)
            self.run_id.textChanged.connect(self._clear)
            self.open_web.clicked.connect(self._open_web)
            self._clear()

        def _clear(self) -> None:
            self.run = None
            self.guidance_editor.clear()
            self.stages.clear()
            self.answer.clear()
            self.answer.hide()
            self.answer_label.hide()
            self.notice.setText("Enter a run ID or generate one for a new plan.")
            self._controls()

        def _controls(self) -> None:
            busy = self.timer.isActive()
            identity = self.run_id.text().strip()
            try:
                valid = bool(_uuid(identity))
            except ValueError:
                valid = False
            ready = valid and not busy
            may_mutate = ready and identity not in self.unconfirmed
            self.run_id.setEnabled(not busy)
            self.new_id.setEnabled(not busy)
            self.load_plan.setEnabled(not busy)
            self.citations.setEnabled(not busy and self.plan is not None and self.run is None)
            self.source_browser.setEnabled(self.citations.isEnabled())
            self.inspect.setEnabled(ready)
            self.history_load.setEnabled(not busy)
            self.benchmarks.setEnabled(not busy)
            self.history_runs.setEnabled(not busy and self.history_runs.count() > 0)
            self.history_older.setEnabled(
                not busy
                and self.history_page is not None
                and self.history_page.next_before is not None
            )
            self.history_open.setEnabled(self.history_runs.isEnabled())
            self.open_web.setEnabled(self.run is not None and not busy)
            self.start_button.setEnabled(may_mutate and self.plan is not None and self.run is None)
            self.advance_button.setEnabled(
                may_mutate
                and self.run is not None
                and self.run.can_advance
                and not (self.run.can_guide and self.guidance_editor.toPlainText())
            )
            can_guide = self.run is not None and self.run.can_guide
            self.guidance_editor.setVisible(can_guide)
            self.guidance_editor.setEnabled(may_mutate)
            self.guide_button.setVisible(can_guide)
            self.guide_button.setEnabled(
                may_mutate and can_guide and bool(self.guidance_editor.toPlainText())
            )
            self.interrupt_button.setEnabled(
                may_mutate and self.run is not None and self.run.can_interrupt
            )
            retry = self.run is not None and self.run.token_limit == "retry_available"
            self.advance_button.setText("Retry with shorter prompt" if retry else "Advance stage")

        def _load_plan(self) -> None:
            path, _ = QFileDialog.getOpenFileName(
                self, "Choose a research plan", "", "JSON plans (*.json)"
            )
            if path:
                self.plan = None
                self.plan_name.clear()
                self.plan_name.setToolTip("")
                self._dispatch("load", lambda: load_research_plan(Path(path)))

        def _browse_sources(self) -> None:
            draft = self.plan
            if draft is None or not self.source_browser.isEnabled():
                return
            try:
                plan = _object(_json(draft.raw))
                (episode,) = {
                    _uuid(option["request"]["episode_id"])
                    for stage in plan["stages"]
                    for option in (stage, *stage.get("fallbacks", []))
                }
                existing = plan.get("evidence_citations")
            except (TypeError, KeyError, ValueError):
                self.notice.setText(
                    "The plan must identify one task episode to browse its sources."
                )
                return
            selection = browse_retained_citation(
                self, lambda: client_loader().sources(episode), existing
            )
            if selection is not None and self.plan is draft and self.source_browser.isEnabled():
                try:
                    self.plan = plan_with_citations(draft, canonical_json(selection))
                except NativeSettingsError:
                    self.notice.setText("The selected citation would exceed the draft limits.")
                    return
                self.notice.setText(
                    "Verified citation added. Review the exact plan before starting."
                )

        def _edit_citations(self) -> None:
            draft = self.plan
            if not self.citations.isEnabled() or draft is None:
                return
            dialog = QDialog(self)
            dialog.setWindowTitle("Attach exact research citations")
            layout = QVBoxLayout(dialog)
            instructions = QLabel(
                "Paste the evidence_citations JSON object: repository_state_id, "
                "allow_hosted_disclosure, and one to four exact citation specs. "
                "Home verifies their sources and byte ranges when the plan starts."
            )
            instructions.setWordWrap(True)
            layout.addWidget(instructions)
            editor = QPlainTextEdit()
            editor.setAccessibleName("Exact citation selection JSON")
            existing = _object(_json(draft.raw)).get("evidence_citations")
            if existing is not None:
                editor.setPlainText(json.dumps(existing, ensure_ascii=False, indent=2))
            layout.addWidget(editor)
            error = QLabel()
            error.setWordWrap(True)
            layout.addWidget(error)
            buttons = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
            )
            buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Apply to draft")
            layout.addWidget(buttons)

            def apply() -> None:
                try:
                    updated = plan_with_citations(draft, editor.toPlainText())
                except NativeSettingsError:
                    error.setText(
                        "Use a valid selection of one to four distinct citations with an explicit disclosure choice."
                    )
                    return
                if self.plan is draft and self.citations.isEnabled():
                    self.plan = updated
                    self.notice.setText(
                        "Citations added to the draft. Review the exact plan before starting."
                    )
                dialog.accept()

            buttons.accepted.connect(apply)
            buttons.rejected.connect(dialog.reject)
            dialog.resize(620, 360)
            dialog.exec()
            dialog.deleteLater()

        def _save_guidance(self) -> None:
            run = self.run
            if run is None or not self.guide_button.isEnabled():
                return
            try:
                constraints = _guidance(self.guidance_editor.toPlainText().split("\n"))
            except ValueError:
                self.notice.setText(errors["guidance"])
                return
            answer = QMessageBox.question(
                self,
                "Save stage guidance",
                "Save these exact constraints? Advancing the stage may disclose them to the configured model.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if (
                answer == QMessageBox.StandardButton.Yes
                and self.run is run
                and self.guide_button.isEnabled()
            ):
                self._dispatch("guide", lambda: client_loader().guide(run, constraints))

        def _inspect(self) -> None:
            if self.inspect.isEnabled():
                identity = self.run_id.text().strip()
                reader = read
                self._dispatch(
                    "inspect",
                    lambda: (
                        reader(identity) if reader is not None else client_loader().read(identity)
                    ),
                )

        def _load_history(self, before: str | None = None) -> None:
            self.history_page = None
            self.history_runs.clear()
            self._dispatch("history", lambda: client_loader().history(before))

        def _older_runs(self) -> None:
            if self.history_page is not None and self.history_page.next_before is not None:
                self._load_history(self.history_page.next_before)

        def _open_saved_run(self) -> None:
            identity = self.history_runs.currentData()
            if self.history_open.isEnabled() and isinstance(identity, str):
                self.run_id.setText(identity)
                self._inspect()

        def _start_run(self) -> None:
            draft = self.plan
            if not self.start_button.isEnabled() or draft is None:
                return
            identity = self.run_id.text().strip()
            dialog = QDialog(self)
            dialog.setWindowTitle("Review and start research")
            layout = QVBoxLayout(dialog)
            explanation = QLabel(f"Start run {identity} with {draft.name}?")
            explanation.setTextFormat(Qt.TextFormat.PlainText)
            explanation.setWordWrap(True)
            layout.addWidget(explanation)
            text = QPlainTextEdit()
            text.setReadOnly(True)
            text.setPlainText(draft.raw.decode("utf-8"))
            layout.addWidget(text, 1)
            buttons = QDialogButtonBox(
                QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
            )
            buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Start run")
            buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            dialog.resize(660, 440)
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            dialog.deleteLater()
            if accepted:
                self._dispatch("start", lambda: client_loader().start(identity, draft))

        def _advance(self) -> None:
            run = self.run
            if not self.advance_button.isEnabled() or run is None:
                return
            question = (
                f"Advance the current stage, {STAGE_LABELS[run.stage_index]}, for run {run.run_id}?\n\n"
                "An eligible job may use the configured model and budget."
            )
            if (
                QMessageBox.question(
                    self,
                    self.advance_button.text(),
                    question,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                == QMessageBox.StandardButton.Yes
            ):
                self._dispatch("advance", lambda: client_loader().advance(run))

        def _interrupt(self) -> None:
            run = self.run
            if not self.interrupt_button.isEnabled() or run is None:
                return
            question = (
                f"Interrupt run {run.run_id}?\n\n"
                "Potbot will prevent new stages and request cancellation of linked jobs. "
                "An in-flight job may still require reconciliation."
            )
            if (
                QMessageBox.question(
                    self,
                    "Interrupt run",
                    question,
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                == QMessageBox.StandardButton.Yes
            ):
                # The confirmation dialog runs its own event loop.
                if self.run is run and self.interrupt_button.isEnabled():
                    self._dispatch("interrupt", lambda: client_loader().interrupt(run))

        def _dispatch(
            self,
            action: str,
            call: Callable[
                [], ResearchRun | ReviewedResearchPlan | ResearchHistory | BenchmarkPage
            ],
        ) -> None:
            if self.timer.isActive():
                return
            identity = self.run_id.text().strip()
            (self.history_notice if action in {"history", "benchmarks"} else self.notice).setText(
                pending_messages[action]
            )
            self.timer.start()
            self._controls()

            def worker() -> None:
                try:
                    results.put((action, identity, call(), ""))
                except NativeSettingsError as error:
                    results.put((action, identity, None, error.code))
                except Exception:
                    results.put((action, identity, None, "unavailable"))

            threading.Thread(target=worker, name="potbot-checked-research", daemon=True).start()

        def _finish(self) -> None:
            try:
                action, identity, value, error = results.get_nowait()
            except Empty:
                return
            self.timer.stop()
            if action == "benchmarks":
                if isinstance(value, BenchmarkPage):
                    self.history_notice.clear()
                    dialog = benchmark_dialog(self, value)
                    if dialog.exec():
                        self.run_id.setText(dialog.property("anchor"))
                        self._controls()
                        self._inspect()
                    dialog.deleteLater()
                else:
                    self.history_notice.setText(
                        "Cannot load benchmark evidence for this workspace."
                    )
            elif action == "history":
                if isinstance(value, ResearchHistory):
                    self.history_page = value
                    for item in value.items:
                        self.history_runs.addItem(
                            f"{item.created_at[:19].replace('T', ' ')} UTC · "
                            f"{item.state.capitalize()} · {item.run_id}",
                            item.run_id,
                        )
                    self.history_notice.setText("" if value.items else "No runs on this page.")
                else:
                    self.history_notice.setText("Cannot load saved runs for this workspace.")
            elif isinstance(value, ResearchRun):
                self.unconfirmed.discard(identity)
                self._display(value)
            elif isinstance(value, ReviewedResearchPlan):
                self.plan = value
                self.plan_name.setText(value.name)
                self.plan_name.setToolTip(value.name)
                self.notice.setText("Review the selected plan when starting the run.")
            else:
                if action in {"start", "advance", "interrupt", "guide"} and error not in {
                    "setup",
                    "plan",
                    "configuration",
                    "run_id",
                    "rejected",
                    "guidance",
                }:
                    self.unconfirmed.add(identity)
                if action == "inspect" and self.run is not None:
                    self.unconfirmed.add(identity)
                self.notice.setText(
                    "Command outcome unconfirmed. Inspect the run before issuing another command."
                    if identity in self.unconfirmed
                    else errors.get(error, "Home is unavailable. Inspect the run again to retry.")
                )
            self._controls()

        def _display(self, run: ResearchRun) -> None:
            previous = self.run
            self.run = run
            if previous is None or previous.stage_index != run.stage_index or run.guidance:
                self.guidance_editor.clear()
            self.stages.clear()
            self.answer.clear()
            self.answer.hide()
            self.answer_label.hide()
            summary = run.state.capitalize()
            if run.error_code:
                summary += " · " + run.error_code.replace("_", " ")
            if run.token_limit:
                summary += "\n" + TOKEN_LIMIT[run.token_limit]
            if run.state == "interrupted" and (run.check_job_id or run.job_id):
                summary += "\nLinked jobs may still require reconciliation."
            self.notice.setText(summary)
            for i, (label, stage) in enumerate(zip(STAGE_LABELS, run.stages, strict=True)):
                status = (
                    "Completed"
                    if stage.receipt
                    else run.state.capitalize()
                    if i == run.stage_index
                    else "Pending"
                )
                item = QTreeWidgetItem(self.stages, [label, status, stage.model])
                if stage.preferred:
                    name, availability = stage.preferred
                    QTreeWidgetItem(
                        item,
                        ["First choice in plan", availability.replace("_", " ").capitalize(), name],
                    )
                if stage.reason:
                    QTreeWidgetItem(item, ["Selection reason", "", SELECTION_REASONS[stage.reason]])
                if stage.study_sha256:
                    QTreeWidgetItem(
                        item, ["Reviewed study SHA-256", "", stage.study_sha256]
                    ).setToolTip(2, stage.study_sha256)
                if i == run.stage_index and run.guidance:
                    for constraint in run.guidance:
                        QTreeWidgetItem(item, ["Saved stage guidance", "", constraint]).setToolTip(
                            2, constraint
                        )
                for model, availability in stage.candidates:
                    QTreeWidgetItem(
                        item,
                        ["Alternative model", availability.replace("_", " ").capitalize(), model],
                    )
                if stage.model_history:
                    evidence = QTreeWidgetItem(item, ["Model history at plan start"])
                    for observation in stage.model_history:
                        self._show_model_history(evidence, observation, i == 2)
                    if stage.verification_focus:
                        focus = (
                            "Recount each label"
                            if stage.verification_focus == "counts"
                            else "Filter by capacity before comparing costs"
                        )
                        QTreeWidgetItem(evidence, ["Prompt guidance", "", focus])
                    if stage.comparison:
                        measured = stage.comparison
                        value = (
                            f"{measured.matched_inputs} matched inputs · {measured.first_total:,} → "
                            f"{measured.selected_total:,} {COMPARISON_METRICS[measured.metric]}"
                        )
                        QTreeWidgetItem(
                            evidence, ["First available → selected", "", value]
                        ).setToolTip(2, value)
                if stage.receipt:
                    for caption, value in zip(
                        ("Decision", "Output SHA-256"), stage.receipt, strict=True
                    ):
                        receipt = QTreeWidgetItem(item, [caption, "", value])
                        receipt.setToolTip(2, value)
                checkpoint = (
                    (
                        ("Decision", run.decision_id),
                        ("Check job", run.check_job_id),
                        ("Model job", run.job_id),
                    )
                    if i == run.stage_index
                    else ()
                )
                for caption, identity in checkpoint:
                    if identity is not None:
                        linked = QTreeWidgetItem(item, [caption, "", identity])
                        linked.setToolTip(2, identity)
                if (
                    stage.candidates
                    or any(identity for _, identity in checkpoint)
                    or (i == run.stage_index and run.guidance)
                ):
                    item.setExpanded(True)
            if run.answer is not None and run.assessment is not None:
                self.answer_label.setText(ASSESSMENTS[run.assessment])
                self.answer.setPlainText(run.answer)
                self.answer_label.show()
                self.answer.show()

        @staticmethod
        def _show_model_history(
            parent: QTreeWidgetItem, observation: ResearchModelHistory, synthesis: bool
        ) -> None:
            item = QTreeWidgetItem(
                parent,
                ["Model", observation.status.replace("_", " ").capitalize(), observation.model],
            )
            if observation.context_profile:
                QTreeWidgetItem(
                    item, ["Context profile", "", CONTEXT_PROFILES[observation.context_profile]]
                )
            measured = observation.performance
            if measured is None:
                QTreeWidgetItem(item, ["Earlier attempts", "Not recorded"])
            elif not measured.attempts:
                QTreeWidgetItem(item, ["Earlier attempts", "", "No comparable earlier attempts"])
            else:
                QTreeWidgetItem(
                    item,
                    [
                        "Earlier attempts",
                        "",
                        f"{measured.attempts} across {measured.tasks} distinct tasks",
                    ],
                )
                QTreeWidgetItem(
                    item,
                    ["Stage contract passed", "", f"{measured.adopted} of {measured.attempts}"],
                )
                QTreeWidgetItem(
                    item,
                    [
                        "Workflow completed",
                        "",
                        f"{measured.completed_workflows} of {measured.attempts}",
                    ],
                )
                if synthesis:
                    QTreeWidgetItem(
                        item,
                        [
                            "Independent fact checks",
                            "",
                            f"{measured.fact_passes} passed, {measured.fact_failures} failed",
                        ],
                    )
                if (
                    measured.reviewed_acceptable
                    or measured.reviewed_regression
                    or measured.reviewed_inconclusive
                ):
                    QTreeWidgetItem(
                        item,
                        [
                            "Independent outcome reviews",
                            "",
                            f"{measured.reviewed_acceptable} acceptable, {measured.reviewed_regression} regression, "
                            f"{measured.reviewed_inconclusive} inconclusive",
                        ],
                    )
            if observation.graded_tasks is not None:
                passed, failed = observation.graded_tasks
                QTreeWidgetItem(
                    item, ["Comparable graded tasks", "", f"{passed} passed, {failed} failed"]
                )

        def _open_web(self) -> None:
            if self.run is not None:
                QDesktopServices.openUrl(QUrl(self.run.workbench_url))

        def closeEvent(self, event: Any) -> None:
            self.timer.stop()
            super().closeEvent(event)

    return CheckedResearchWidget()
