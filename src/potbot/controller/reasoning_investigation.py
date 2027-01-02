"""R3/R4 bounded multi-model hypothesis generation and admitted evidence discovery.

This is a *single-owner* reasoning runner over ReasoningTree snapshots. It does
not provide distributed PostgreSQL fencing, task-budget accounting or autonomous
MCP installation. Only explicitly bound, host-authorized evidence tools may run;
model output is data, never an execution authorization.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast
from uuid import UUID

from potbot.controller.public_home_test_scope import (
    BROWSER_PURPOSE,
    RESEARCH_PURPOSE,
    PublicHomeTestScope,
)
from potbot.controller.reasoning_budget import ReasoningBudgetJournal
from potbot.controller.reasoning_evaluation import parse_critiques, rank_branches
from potbot.controller.reasoning_fork import (
    CompletedInvalidFork,
    ForkCall,
    ForkReply,
    PreparedForkCall,
    ReasoningForkExecutor,
)
from potbot.controller.reasoning_fork_registry import LiveFork
from potbot.controller.reasoning_runtime import (
    PostgresReasoningStore,
    PostgresSteeringInbox,
    ReasoningContextChanged,
    ReasoningDispatchInterrupted,
)
from potbot.controller.reasoning_steering import SteeringInbox
from potbot.controller.reasoning_temporal import TemporalSteeringController
from potbot.controller.reasoning_tree import ReasoningTree, fork_slots
from potbot.domain.errors import InvalidInputError, ScopeDeniedError, StateMismatchError
from potbot.domain.serialization import content_hash
from potbot.models.hosted_policy import HostedPolicy
from potbot.models.prompt_compiler import ReasoningRole, compile_reasoning_prompt
from potbot.models.providers.contracts import OLLAMA_CPU_PROVIDER, ProviderAPIError
from potbot.models.providers.ollama_cpu import ollama_output_budget
from potbot.tools.temporary import create_directory

if TYPE_CHECKING:
    from potbot.controller.home_evidence_answer import HomeEvidenceAnswer
    from potbot.controller.home_ordinary_answer import (
        OrdinaryFactAnswer,
        SuppliedFactPlan,
        SuppliedFactRequest,
    )
    from potbot.domain.auth import WorkspaceContext
    from potbot.models.action_receipt_projection import ExpectedActionScope
    from potbot.models.provider_outcome_verification import IndependentOutcomeAuthority

SearchChannel = Literal["external_libraries", "external_tools", "internal_workflows"]
_CHANNELS: frozenset[SearchChannel] = frozenset(
    ("external_libraries", "external_tools", "internal_workflows")
)
_SOURCE = re.compile(r"(?:syn|synny)://[a-zA-Z0-9_./:-]{1,256}\Z")
_SOURCE_ID = re.compile(r"[a-zA-Z0-9_.:/-]{1,256}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


@dataclass(frozen=True, slots=True)
class EvidenceFinding:
    """Evidence from a trusted registered tool, not text supplied by the model."""

    source_ref: str
    source_sha256: str
    excerpt: str
    receipt_ref: str

    def __post_init__(self) -> None:
        if not _SOURCE_ID.fullmatch(self.source_ref) or not _DIGEST.fullmatch(self.source_sha256):
            raise InvalidInputError("evidence requires a typed source and source digest")
        if not isinstance(self.excerpt, str) or not 1 <= len(self.excerpt.encode()) <= 4096:
            raise InvalidInputError("evidence excerpt must be bounded")
        if not isinstance(self.receipt_ref, str) or not (
            re.fullmatch(r"sha256:[0-9a-f]{64}", self.receipt_ref)
            or re.fullmatch(r"syn://event/[a-zA-Z0-9_.:/-]{1,128}", self.receipt_ref)
        ):
            raise InvalidInputError("evidence requires a bounded invocation receipt")

    def to_dict(self) -> dict[str, str]:
        return {
            "source_ref": self.source_ref,
            "source_sha256": self.source_sha256,
            "excerpt": self.excerpt,
            "receipt_ref": self.receipt_ref,
        }


class EvidenceInvoker(Protocol):
    """Host-owned executor must enforce workspace, Cog scope and tool policy."""

    def __call__(self, *, query: str, limit: int, run_id: str) -> tuple[EvidenceFinding, ...]: ...


@dataclass(frozen=True, slots=True)
class RegisteredEvidenceTool:
    tool_id: str
    channel: SearchChannel
    type_ref: str
    invoke: EvidenceInvoker
    query_hint: str | None = None
    ready: Callable[[], bool] | None = None
    public_test_projection: bool = False

    def __post_init__(self) -> None:
        if (
            not isinstance(self.tool_id, str)
            or not self.tool_id
            or len(self.tool_id) > 128
            or self.channel not in _CHANNELS
            or not _SOURCE.fullmatch(self.type_ref)
            or not callable(self.invoke)
            or (self.ready is not None and not callable(self.ready))
            or (
                self.query_hint is not None
                and (not isinstance(self.query_hint, str) or not 1 <= len(self.query_hint) <= 512)
            )
        ):
            raise InvalidInputError("evidence tool must be a typed, admitted registration")


class EvidenceGateway:
    """No tool auto-discovery: registration is a trusted host operation.

    Tool results must carry the source digest and an admitted execution receipt.
    Failure is not evidence. The gateway never retries an uncertain invocation.
    """

    def __init__(
        self,
        tools: tuple[RegisteredEvidenceTool, ...] = (),
        *,
        local_only: bool = False,
        public_test_scope: PublicHomeTestScope | None = None,
        public_test_current: Callable[[], bool] | None = None,
        public_test_claim: Callable[[], bool] | None = None,
        public_test_finalize: Callable[[str], str] | None = None,
    ) -> None:
        if not isinstance(tools, tuple) or len(tools) > 12:
            raise InvalidInputError("evidence registrations must be bounded")
        if any(not isinstance(t, RegisteredEvidenceTool) for t in tools):
            raise InvalidInputError("evidence tools must be registered instances")
        identities = [(t.channel, t.tool_id) for t in tools]
        if len(set(identities)) != len(identities):
            raise InvalidInputError("evidence tools must have unique channel identities")
        if type(local_only) is not bool:
            raise InvalidInputError("Evidence disclosure boundary must be explicit")
        if public_test_scope is not None and (
            not isinstance(public_test_scope, PublicHomeTestScope)
            or local_only
            or not tools
            or public_test_scope.purpose not in {BROWSER_PURPOSE, RESEARCH_PURPOSE}
            or any(
                t.public_test_projection is not True
                or (t.tool_id, t.channel, t.query_hint)
                != (
                    (
                        "potbot.browser.observe.v1",
                        "external_tools",
                        "verify approved browser display URL",
                    )
                    if public_test_scope.purpose == BROWSER_PURPOSE
                    else (
                        "potbot.research.public-citations.v1",
                        "external_libraries",
                        "read approved public research citations",
                    )
                )
                for t in tools
            )
            or not callable(public_test_current)
            or not callable(public_test_claim)
            or (
                public_test_scope.purpose == RESEARCH_PURPOSE and not callable(public_test_finalize)
            )
        ):
            raise InvalidInputError("Hosted test scope needs explicitly public projected tools")
        self._tools = tools
        self.local_only = local_only
        self.public_test_scope = public_test_scope
        self.public_test_current = public_test_current or (lambda: False)
        self.public_test_claim = public_test_claim or (lambda: False)
        self.public_test_finalize = public_test_finalize or (lambda text: text)

    def available(self) -> tuple[dict[str, str], ...]:
        return tuple(
            {
                "tool_id": tool.tool_id,
                "channel": tool.channel,
                "type_ref": tool.type_ref,
                **({"query_hint": tool.query_hint} if tool.query_hint else {}),
            }
            for tool in self._tools
            if tool.ready is None or tool.ready()
        )

    def supports_query(self, channel: SearchChannel, query: str) -> bool:
        return any(
            tool.channel == channel
            and (tool.ready is None or tool.ready())
            and (tool.query_hint is None or query.strip().casefold() == tool.query_hint.casefold())
            for tool in self._tools
        )

    def search(
        self, *, channel: SearchChannel, query: str, run_id: str, limit: int = 3
    ) -> tuple[EvidenceFinding, ...]:
        if (
            channel not in _CHANNELS
            or not isinstance(query, str)
            or not query.strip()
            or len(query) > 512
        ):
            raise InvalidInputError("evidence query is invalid or unbounded")
        if type(limit) is not int or not 1 <= limit <= 5:
            raise InvalidInputError("evidence query result bound is invalid")
        if not isinstance(run_id, str) or not run_id or len(run_id) > 128:
            raise InvalidInputError("evidence run identity is invalid")
        tools = [
            t
            for t in self._tools
            if t.channel == channel
            and (t.ready is None or t.ready())
            and (t.query_hint is None or query.strip().casefold() == t.query_hint.casefold())
        ]
        if not tools:
            return ()
        # An installed Cog binding is *not* implied by a model's chosen name.
        result = tools[0].invoke(query=query, limit=limit, run_id=run_id)
        if (
            not isinstance(result, tuple)
            or len(result) > limit
            or any(not isinstance(entry, EvidenceFinding) for entry in result)
        ):
            raise InvalidInputError("admitted evidence tool returned invalid records")
        if self.public_test_scope is not None and any(
            finding.source_ref != "public-browser-observation"
            if self.public_test_scope.purpose == BROWSER_PURPOSE
            else re.fullmatch(r"public-research:S[1-5]", finding.source_ref) is None
            for finding in result
        ):
            raise ScopeDeniedError(
                "Public hosted test must not disclose private artifact references"
            )
        return result


@dataclass(frozen=True, slots=True)
class EvidenceQuery:
    channel: SearchChannel
    query: str


@dataclass(frozen=True, slots=True)
class Hypothesis:
    hypothesis: str
    assumptions: tuple[str, ...]
    questions: tuple[EvidenceQuery, ...]


def parse_hypotheses(raw: str) -> tuple[Hypothesis, ...]:
    """Validate model proposals as data; reject extra authority or tool commands."""
    if not isinstance(raw, str) or len(raw.encode()) > 32768:
        raise InvalidInputError("hypothesis response must be bounded text")

    def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        record: dict[str, Any] = {}
        for key, value in pairs:
            if key in record:
                raise ValueError("duplicate JSON key")
            record[key] = value
        return record

    try:
        record = json.loads(
            raw,
            object_pairs_hook=reject_duplicate_keys,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()),
        )
    except (ValueError, TypeError):
        raise InvalidInputError("hypothesis response must be a JSON object") from None
    if not isinstance(record, dict) or set(record) != {"hypotheses"}:
        raise InvalidInputError("hypothesis response has unsupported fields")
    items = record["hypotheses"]
    if not isinstance(items, list) or not 1 <= len(items) <= 3:
        raise InvalidInputError("expected one to three hypotheses")
    found: list[Hypothesis] = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {
            "hypothesis",
            "assumptions",
            "questions",
        }:
            raise InvalidInputError("hypothesis record has unsupported fields")
        title = item["hypothesis"]
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 2000:
            raise InvalidInputError("hypothesis text is missing or unbounded")
        assumptions = item["assumptions"]
        questions = item["questions"]
        if (
            not isinstance(assumptions, list)
            or len(assumptions) > 3
            or any(
                not isinstance(value, str) or not value.strip() or len(value) > 512
                for value in assumptions
            )
        ):
            raise InvalidInputError("hypothesis assumptions must be bounded")
        if not isinstance(questions, list) or len(questions) > 3:
            raise InvalidInputError("hypothesis questions must be bounded")
        parsed: list[EvidenceQuery] = []
        for question in questions:
            if (
                not isinstance(question, dict)
                or set(question) != {"channel", "query"}
                or question["channel"] not in _CHANNELS
                or not isinstance(question["query"], str)
                or not question["query"].strip()
                or len(question["query"]) > 512
            ):
                raise InvalidInputError("hypothesis evidence query must select a known channel")
            parsed.append(EvidenceQuery(question["channel"], question["query"]))
        found.append(Hypothesis(title.strip(), tuple(assumptions), tuple(parsed)))
    return tuple(found)


def parse_steering(raw: str) -> dict[str, Any]:
    """Parse one bounded model suggestion; this never authorizes execution."""
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > 8192:
        raise InvalidInputError("steering response is unbounded")

    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate steering key")
            result[key] = value
        return result

    try:
        value = json.loads(
            raw,
            object_pairs_hook=no_duplicates,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()),
        )
    except (ValueError, TypeError):
        raise InvalidInputError("steering decision must be valid JSON") from None
    if not isinstance(value, dict) or set(value) != {
        "decision",
        "explanation",
        "branch_id",
        "hypothesis",
    }:
        raise InvalidInputError("steering decision has unsupported fields")
    if value["decision"] not in {
        "spawn_hypothesis",
        "reopen_branch",
        "no_change",
        "needs_clarification",
    }:
        raise InvalidInputError("invalid steering decision")
    if not isinstance(value["explanation"], str) or not 1 <= len(value["explanation"]) <= 2000:
        raise InvalidInputError("steering explanation must be bounded")
    for field in ("branch_id", "hypothesis"):
        if value[field] is not None and (
            not isinstance(value[field], str) or not 1 <= len(value[field]) <= 2000
        ):
            raise InvalidInputError("steering branch and hypothesis must be bounded")
    return value


class InferenceCallback(Protocol):
    def __call__(
        self,
        model: dict[str, Any],
        system: str,
        prompt: str,
        options: dict[str, Any],
        on_text: Callable[[str], None],
        run_id: str,
        cancelled: Callable[[], bool] | None,
        /,
    ) -> tuple[str, dict[str, int], str]: ...


@dataclass(frozen=True, slots=True)
class InvestigationResult:
    text: str
    usage: dict[str, int]
    finish_reason: str
    provider: str
    invocations: int
    tree_path: Path
    evidence_status: str


class ReasoningInvestigator:
    """Run two independent generators, admitted investigations and synthesis.

    A separate persistent snapshot is created per authorized request. Runtime
    owns one writer; restarts leave interrupted calls indeterminate and never
    replay them. No private reasoning trace or raw chain of thought is stored.
    """

    def __init__(
        self,
        *,
        root: Path,
        gateway: EvidenceGateway | None = None,
        gateway_factory: Callable[[Any, str, str], EvidenceGateway] | None = None,
        max_hypotheses: int = 6,
        max_tool_calls: int = 12,
        token_budget: int = 40000,
        max_rounds: int = 1,
        state_store: PostgresReasoningStore | None = None,
        steering_inbox: Any | None = None,
        budget_journal: ReasoningBudgetJournal | None = None,
        policy: HostedPolicy | None = None,
        scoped_outcome_authority: IndependentOutcomeAuthority | None = None,
    ) -> None:
        if type(max_hypotheses) is not int or not 1 <= max_hypotheses <= 12:
            raise InvalidInputError("hypothesis budget is invalid")
        if type(max_tool_calls) is not int or not 0 <= max_tool_calls <= 64:
            raise InvalidInputError("tool-call budget is invalid")
        if type(token_budget) is not int or not 1000 <= token_budget <= 200000:
            raise InvalidInputError("token budget is invalid")
        if type(max_rounds) is not int or not 1 <= max_rounds <= 4:
            raise InvalidInputError("reasoning expansion rounds must be 1-4")
        if budget_journal is not None and state_store is None:
            raise InvalidInputError("Task-bound reasoning requires a PostgreSQL run lease")
        self.budget_journal = budget_journal
        self.policy = (
            policy
            if policy is not None
            else (budget_journal.policy if budget_journal is not None else None)
        )
        self.max_rounds = max_rounds
        self.state_store = state_store
        self.root = Path(root)
        if gateway_factory is not None and (gateway is not None or not callable(gateway_factory)):
            raise InvalidInputError("Evidence gateway factory must be an independent host binding")
        self.gateway = gateway or EvidenceGateway()
        self.gateway_factory = gateway_factory
        self._scoped_outcome_authority = scoped_outcome_authority
        self.max_hypotheses = max_hypotheses
        self.max_tool_calls = max_tool_calls
        self.token_budget = token_budget
        self.steering_inbox = steering_inbox or SteeringInbox(self.root)

    def plan_supplied_fact(
        self,
        *,
        actor: WorkspaceContext,
        request: SuppliedFactRequest,
    ) -> SuppliedFactPlan:
        """Resolve independently verified uncertainty before any model dispatch.

        Unknown returns the controller answer and no model payload. Verified
        facts may be sent only by an independently admitted synthesis route.
        This host-only plan neither grants qualification nor dispatches.
        """
        from potbot.controller.home_ordinary_answer import plan_supplied_fact

        return plan_supplied_fact(actor, request)

    def answer_supplied_fact(
        self,
        *,
        actor: WorkspaceContext,
        request: SuppliedFactRequest,
        candidate_raw: str | None = None,
        finish_reason: str | None = None,
        allow_controller_fallback: bool = False,
    ) -> OrdinaryFactAnswer:
        """Explicit typed supplied-context Home answer, not external verification.

        Trusted host assembly provides the exact typed source, independently
        of any candidate model output. This method invokes no model or tool and
        changes neither default run() routing nor model qualification.
        """
        from potbot.controller.home_ordinary_answer import answer_supplied_fact

        return answer_supplied_fact(
            actor,
            request,
            candidate_raw=candidate_raw,
            finish_reason=finish_reason,
            allow_controller_fallback=allow_controller_fallback,
        )

    def answer_scoped_action(
        self,
        *,
        actor: WorkspaceContext,
        expected_scope: ExpectedActionScope,
        now: int,
    ) -> HomeEvidenceAnswer:
        """Explicit host-only Home readback path; no model/tool action dispatch.

        Call only with independently selected authorized typed scope. The authority
        is installed in this controller by trusted host assembly, never by a
        request option, user text, prompt, model or arbitrary receipt mapping.
        Ordinary run() routing remains unchanged.
        """
        from potbot.controller.home_evidence_answer import answer_scoped_action

        return answer_scoped_action(actor, expected_scope, self._scoped_outcome_authority, now=now)

    def run(
        self,
        *,
        context: Any,
        run_id: str,
        task: str,
        system: str,
        models: list[dict[str, Any]],
        options: dict[str, Any],
        invoke: InferenceCallback,
        on_text: Callable[[str], None],
        emit: Callable[..., None],
        cancelled: Callable[[], bool] | None = None,
        route_node: Callable[[str, dict[str, Any]], list[dict[str, Any]]] | None = None,
        route_forks: Callable[[str, dict[str, Any], int], list[LiveFork]] | None = None,
    ) -> InvestigationResult:
        """Close a settled failed run with its original durable checkpoint lease."""
        live_tree: ReasoningTree | None = None

        def capture(tree: ReasoningTree) -> None:
            nonlocal live_tree
            live_tree = tree

        try:
            return self._run_impl(
                context=context,
                run_id=run_id,
                task=task,
                system=system,
                models=models,
                options=options,
                invoke=invoke,
                on_text=on_text,
                emit=emit,
                cancelled=cancelled,
                route_node=route_node,
                route_forks=route_forks,
                capture_tree=capture,
            )
        except Exception:
            # Do not reload a local snapshot: it drops the original checkpoint
            # callback and leaves the PostgreSQL lease and steering inbox open.
            if live_tree is not None and live_tree.run_status == "running":
                try:
                    if self.state_store is not None:
                        durable = self.state_store.inspect(context, run_id)
                        if (
                            durable["state"] != "running"
                            or durable["active_dispatch_id"] is not None
                        ):
                            # Preserve a possibly sent invocation for fenced
                            # recovery. Never close it as a settled failure.
                            raise StateMismatchError("reasoning dispatch requires reconciliation")
                    for node in live_tree.nodes.values():
                        if node.state == "running":
                            live_tree.confirm_indeterminate(
                                node.id, "failed before node settlement"
                            )
                        elif node.state == "pending":
                            live_tree.reject(node.id, "run failed before node dispatch")
                    live_tree.close("failed")
                except Exception:
                    # The original provider failure takes precedence over a
                    # failed checkpoint or expired/superseded writer lease.
                    # Never include exception messages or prompt contents.
                    try:
                        emit("reasoning.run.failure_unsettled", run_id=run_id)
                    except Exception:
                        pass
            raise

    def _run_impl(
        self,
        *,
        context: Any,
        run_id: str,
        task: str,
        system: str,
        models: list[dict[str, Any]],
        options: dict[str, Any],
        invoke: InferenceCallback,
        on_text: Callable[[str], None],
        emit: Callable[..., None],
        cancelled: Callable[[], bool] | None = None,
        route_node: Callable[[str, dict[str, Any]], list[dict[str, Any]]] | None = None,
        route_forks: Callable[[str, dict[str, Any], int], list[LiveFork]] | None = None,
        capture_tree: Callable[[ReasoningTree], None],
    ) -> InvestigationResult:
        from potbot.domain.errors import CapabilityUnavailableError

        if not isinstance(context.workspace_id, UUID) or not isinstance(context.principal_id, UUID):
            raise InvalidInputError("reasoning requires provisioned workspace identity")
        if not re.fullmatch(r"[a-f0-9]{32}", run_id):
            raise InvalidInputError("reasoning run must have an opaque generated identity")
        if not models or any(not isinstance(m, dict) or not m.get("model") for m in models):
            raise CapabilityUnavailableError("no eligible reasoning models")
        if not isinstance(task, str) or not task.strip():
            raise InvalidInputError("reasoning task is missing")
        if not isinstance(system, str) or len(system) > 65536:
            raise InvalidInputError("system instructions are unbounded")
        gateway = (
            self.gateway_factory(context, run_id, task) if self.gateway_factory else self.gateway
        )
        if not isinstance(gateway, EvidenceGateway):
            raise InvalidInputError("Host evidence gateway binding is invalid")
        public_scope = gateway.public_test_scope
        marker = options.get("potbot_public_test_grant")
        if marker is not None or public_scope is not None:
            if public_scope is None or not gateway.public_test_current() or route_node is None:
                raise ScopeDeniedError("Prepared public hosted Home test scope is unavailable")
            public_scope.validate_run(context, task, system, options, self.policy)
            models = [
                model
                for model in models
                if public_scope.permits(model, "hypothesis_generator", self.policy)
            ]
            if not models:
                raise CapabilityUnavailableError(
                    "No exact qualified hosted public test reasoning route"
                )
            if not gateway.public_test_claim():
                raise ScopeDeniedError("Prepared public hosted Home test was already claimed")
            # Public-test consent is not consent for forks, local inference, or other routes.
            route_forks = None
            source_route = route_node

            def public_route(role: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
                return [
                    model
                    for model in source_route(role, payload)
                    if public_scope.permits(model, role, self.policy)
                ]

            route_node = public_route
        if gateway.local_only:
            models = [model for model in models if model.get("provider") == OLLAMA_CPU_PROVIDER]
            # Never send private evidence to external models, including through
            # qualified forks or fallback. This first profile admits only single
            # local loopback routes.
            route_forks = None
            original_route = route_node
            if original_route is not None:

                def local_route(role: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
                    return [
                        model
                        for model in original_route(role, payload)
                        if model.get("provider") == OLLAMA_CPU_PROVIDER
                    ]

                route_node = local_route
            if not models:
                raise CapabilityUnavailableError(
                    "Browser observation requires qualified local inference"
                )
        # Only explicit, trusted path configuration; request content cannot set it.
        tree_path = self.root / str(context.workspace_id) / (run_id + ".json")
        if tree_path.exists() or tree_path.is_symlink():
            raise InvalidInputError("reasoning run already exists; never replay")
        if self.root.is_symlink() or tree_path.parent.is_symlink():
            raise InvalidInputError("reasoning directory cannot be a symlink")
        create_directory(tree_path.parent)
        if os.name == "posix":
            os.chmod(tree_path.parent, 0o700)
        task_identity = options.get("potbot_task_id")
        if task_identity is not None and self.budget_journal is None:
            raise InvalidInputError("Task budgeting is not configured for reasoning")
        episode_id = UUID(task_identity) if task_identity is not None else None
        state_store = self.state_store
        lease_token = state_store.start(context, run_id) if state_store is not None else None
        checkpoint = (
            (lambda data: state_store.checkpoint(context, run_id, lease_token, data))
            if state_store is not None and lease_token is not None
            else None
        )
        tree = ReasoningTree(
            tree_path,
            max_nodes=self.max_hypotheses * 3 + 24,
            max_depth=max(3, self.max_rounds + 2),
            token_budget=self.token_budget,
            checkpoint=checkpoint,
        )
        capture_tree(tree)
        tree.save()  # Make the run discoverable by the steering API immediately.
        temporal = (
            TemporalSteeringController(
                state_store,
                cast(PostgresSteeringInbox, self.steering_inbox),
                context,
                run_id,
                lease_token,
                tree,
                emit,
            )
            if state_store is not None
            and lease_token is not None
            and getattr(self.steering_inbox, "supports_temporal", False)
            and public_scope is None
            else None
        )
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        invocations = 0
        hypotheses: list[tuple[Hypothesis, str]] = []
        hypothesis_revisions: dict[str, int] = {}
        last_model_revision = 0
        last_model = models[0]
        seen: set[str] = set()
        # Distinct providers first, deterministic model fallback if only one exists.
        preferred: list[dict[str, Any]] = []
        for candidate in models:
            if candidate["provider"] not in {m["provider"] for m in preferred}:
                preferred.append(candidate)
        for candidate in models:
            if candidate not in preferred:
                preferred.append(candidate)
        generators = (preferred * 2)[:2]

        def stopped() -> None:
            if temporal is not None:
                temporal.check_interrupt()
            if cancelled is not None and cancelled():
                raise CapabilityUnavailableError("reasoning run cancelled before dispatch")

        def cancellation_requested() -> bool:
            return bool(
                (cancelled is not None and cancelled())
                or (temporal is not None and temporal.interrupted())
            )

        class CompletedInvalidAnswer(InvalidInputError):
            pass

        class CandidateNotStarted(CapabilityUnavailableError):
            pass

        def output_budget(
            model: dict[str, Any],
            system: str,
            prompt: str,
            maximum: int,
            *,
            plain_text: bool = False,
        ) -> int:
            if model["provider"] != OLLAMA_CPU_PROVIDER:
                return maximum
            profile = (
                self.policy.local_generation(model["model"]) if self.policy is not None else None
            )
            manifest = (
                self.policy.rule(OLLAMA_CPU_PROVIDER, model["model"]).ollama_manifest_sha256
                if plain_text and profile is not None and self.policy is not None
                else None
            )
            return min(
                maximum,
                ollama_output_budget(
                    system,
                    prompt,
                    profile,
                    model=model["model"],
                    manifest_sha256=manifest,
                    plain_text=plain_text,
                ),
            )

        def model_call_once(
            model: dict[str, Any],
            role: ReasoningRole,
            payload: dict[str, Any],
            parent: str | None,
            final: bool = False,
        ) -> str:
            nonlocal invocations, last_model_revision, last_model
            if gateway.local_only and model.get("provider") != OLLAMA_CPU_PROVIDER:
                raise CapabilityUnavailableError(
                    "Browser observation may not leave local inference"
                )
            if public_scope is not None:
                public_scope.validate_run(context, task, system, options, self.policy)
                if (
                    not gateway.public_test_current()
                    or not public_scope.permits(model, role, self.policy)
                    or invocations >= public_scope.max_invocations
                ):
                    raise ScopeDeniedError(
                        "Prepared public hosted Home test route changed or exhausted"
                    )
                if self.steering_inbox.pending(steering_actor(), run_id):
                    raise ScopeDeniedError(
                        "New private context is outside the prepared public test"
                    )
            # A raced context update can rebuild an undispatched prompt. It
            # can never cause a sent or uncertain invocation to be replayed.
            for _recompile in range(4):
                stopped()
                if temporal is not None:
                    temporal.background()
                    stopped()
                packet = compile_reasoning_prompt(
                    model=f"{model['provider']}/{model['model']}",
                    role=role,
                    task=task,
                    constraints=tuple(system[i : i + 2000] for i in range(0, len(system), 2000)),
                    context={**payload, **temporal.prompt_context()} if temporal else payload,
                )
                allowance = min(8192, max(1024, self.token_budget // 4))
                output_limit = output_budget(
                    model,
                    packet.system,
                    packet.user,
                    min(options["max_output_tokens"], 2048, allowance // 2),
                    plain_text=(
                        role == "synthesizer" and options.get("response_format", "text") == "text"
                    ),
                )
                if output_limit < 1:
                    raise CandidateNotStarted("Pinned local context cannot fit reasoning node")
                node = tree.add(
                    f"{role}:{model['provider']}/{model['model']}",
                    parent_id=parent,
                    model_id=f"{model['provider']}/{model['model']}",
                    max_tokens=allowance,
                    prompt_hash=packet.identity,
                    role=role,
                )
                claim = tree.claim(node.id)
                if claim is None or claim.claim_token is None:
                    raise InvalidInputError("reasoning token reservation unavailable")
                emit(
                    "reasoning.node.started",
                    run_id=run_id,
                    node_id=node.id,
                    role=role,
                    model=model["model"],
                    prompt_hash=packet.identity,
                )
                selection_options = {
                    **options,
                    "max_output_tokens": output_limit,
                    "_reasoning_role": role,
                }
                if role != "synthesizer" and model["provider"] in {
                    "openai",
                    "gemini",
                    "ollama",
                }:
                    selection_options["response_format"] = "json_object"
                ticket = None
                if episode_id is not None:
                    assert self.budget_journal is not None and lease_token is not None
                    ticket = self.budget_journal.prepare(
                        context,
                        run_id=run_id,
                        node_id=node.id,
                        lease_token=lease_token,
                        episode_id=episode_id,
                        provider=model["provider"],
                        model=model["model"],
                        protocol=model.get("protocol"),
                        prompt_hash=packet.identity,
                        system=packet.system,
                        prompt=packet.user,
                        max_output_tokens=output_limit,
                        timeout_seconds=min(120, self.budget_journal.policy.max_timeout_seconds),
                    )
                dispatch_id = None
                invocation_started = False
                dispatch_observed = False
                try:
                    if temporal is not None:
                        assert state_store is not None and lease_token is not None
                        dispatch_id = state_store.begin_dispatch(
                            context,
                            run_id,
                            lease_token,
                            node_id=node.id,
                            kind="model",
                            context_epoch=tree.context_epoch,
                        )
                    if ticket is not None:
                        assert self.budget_journal is not None and lease_token is not None
                        self.budget_journal.dispatch(context, ticket, lease_token)
                    started_at = time.monotonic()
                    if public_scope is not None:
                        public_scope.validate_run(context, task, system, options, self.policy)
                        if not gateway.public_test_current() or not public_scope.permits(
                            model, role, self.policy, options=selection_options
                        ):
                            raise ScopeDeniedError(
                                "Prepared public hosted route configuration changed before dispatch"
                            )
                    invocation_started = True
                    output, measured, finish = invoke(
                        model,
                        packet.system,
                        packet.user,
                        selection_options,
                        lambda _delta: None,
                        run_id,
                        cancellation_requested if temporal else cancelled,
                    )
                    invocations += 1
                    if ticket is not None:
                        assert self.budget_journal is not None
                        self.budget_journal.observe(
                            context,
                            ticket,
                            measured,
                            elapsed_ms=int((time.monotonic() - started_at) * 1000),
                            rate_provider=model["provider"],
                            rate_model=model["model"],
                        )
                    if finish not in {"stop", "length"}:
                        raise CapabilityUnavailableError(
                            "reasoning model completion was interrupted"
                        )
                    if (
                        any(type(measured.get(k)) is not int or measured[k] < 0 for k in usage)
                        or measured["total_tokens"] <= 0
                        or measured["prompt_tokens"] + measured["completion_tokens"]
                        > measured["total_tokens"]
                    ):
                        raise InvalidInputError("provider returned invalid usage")
                    if measured["total_tokens"] > allowance:
                        raise InvalidInputError(
                            "reported tokens exceed the reserved node allowance"
                        )
                    if dispatch_id is not None:
                        assert state_store is not None and lease_token is not None
                        state_store.finish_dispatch(
                            context,
                            run_id,
                            lease_token,
                            dispatch_id,
                            outcome="completed",
                        )
                        dispatch_observed = True
                except Exception as error:
                    confirmed_unsent = (
                        invocation_started
                        and isinstance(error, ProviderAPIError)
                        and error.dispatched is False
                    )
                    if ticket is not None:
                        assert self.budget_journal is not None
                        if confirmed_unsent:
                            self.budget_journal.confirmed_not_started(context, ticket)
                        else:
                            self.budget_journal.uncertain(context, ticket)
                    if dispatch_id is not None and not dispatch_observed:
                        assert state_store is not None and lease_token is not None
                        state_store.finish_dispatch(
                            context,
                            run_id,
                            lease_token,
                            dispatch_id,
                            outcome="indeterminate"
                            if invocation_started and not confirmed_unsent
                            else "not_started",
                        )
                    if confirmed_unsent:
                        tree.confirm_not_started(
                            node.id, "provider confirmed generation not submitted"
                        )
                        raise CandidateNotStarted(
                            "Reasoning candidate was not dispatched"
                        ) from error
                    if isinstance(error, ReasoningContextChanged) and not invocation_started:
                        tree.confirm_not_started(node.id, "context changed before dispatch")
                        continue
                    if temporal is not None:
                        temporal.check_interrupt()
                    raise
                tree.finish(
                    node.id,
                    claim.claim_token,
                    output[:32768] if finish == "stop" else "",
                    tokens=measured["total_tokens"],
                )
                for key in usage:
                    usage[key] += measured[key]
                emit(
                    "reasoning.node.completed",
                    run_id=run_id,
                    node_id=node.id,
                    role=role,
                    usage=measured,
                    prompt_hash=packet.identity,
                )
                stopped()
                last_model_revision = node.revision
                # A completed but malformed reply still incurred its known
                # usage. Validate outside the uncertain-dispatch handler, after
                # original accounting and completion evidence are retained.
                from potbot.controller.reasoning_result_contracts import (
                    validate_reasoning_output,
                )

                try:
                    if finish != "stop":
                        raise InvalidInputError("Confirmed truncated reasoning completion")
                    validate_reasoning_output(role, output, payload, strict_steering=False)
                    if (
                        public_scope is not None
                        and public_scope.purpose == RESEARCH_PURPOSE
                        and role == "synthesizer"
                    ):
                        output = gateway.public_test_finalize(output)
                except (InvalidInputError, StateMismatchError) as exc:
                    if tree.nodes[node.id].state != "completed":
                        raise
                    tree.reject(node.id, "completed response failed output contract")
                    raise CompletedInvalidAnswer(str(exc)) from exc
                last_model = model
                if final:
                    on_text(output)
                return output
            raise ReasoningContextChanged("background context changed repeatedly before dispatch")

        def model_fork(
            deployment: LiveFork,
            role: ReasoningRole,
            payload: dict[str, Any],
            parent: str | None,
            final: bool,
        ) -> str:
            nonlocal invocations, last_model_revision, last_model
            if state_store is None or lease_token is None or route_forks is None:
                raise CapabilityUnavailableError(
                    "A qualified fork requires durable graph ownership"
                )
            fork_token = lease_token
            fork_selector = route_forks
            stopped()
            if temporal is not None:
                temporal.background()
                stopped()
            approval = deployment.approval
            recipe = approval.recipe
            allowance = min(
                8192,
                max(1024, self.token_budget // 4),
                (tree.token_budget - tree.spent_tokens) // (len(recipe.branches) + 1),
            )
            packet = compile_reasoning_prompt(
                model="potbot/fork",
                role=role,
                task=task,
                constraints=tuple(system[i : i + 2000] for i in range(0, len(system), 2000)),
                context={**payload, **temporal.prompt_context()} if temporal else payload,
                variant="generic",
            )
            selection_options = {
                **options,
                "max_output_tokens": recipe.max_output_tokens,
                "_reasoning_role": role,
                "response_format": "text",
            }
            member_routes = dict(
                zip(
                    (*fork_slots(len(recipe.branches)), "join"),
                    deployment.routes,
                    strict=True,
                )
            )
            measured_by_node: dict[str, dict[str, int]] = {}
            from threading import Lock

            from potbot.models.model_io_adapters import (
                adapt_graph_input,
                adapt_graph_output,
            )

            measured_lock = Lock()

            def current() -> bool:
                return approval.current(context) and any(
                    candidate == deployment
                    for candidate in fork_selector(role, payload, recipe.max_output_tokens)
                )

            def prepare(calls: tuple[ForkCall, ...]) -> tuple[PreparedForkCall, ...]:
                stopped()
                if not current():
                    raise CapabilityUnavailableError(
                        "Fork model or approval changed before admission"
                    )
                requests = []
                wire: dict[str, tuple[str, str]] = {}
                for call in calls:
                    if call.slot not in member_routes:
                        raise InvalidInputError("Unknown admitted fork slot")
                    route = member_routes[call.slot]
                    wire[call.node_id] = adapt_graph_input(
                        call.member.io_profile,
                        call.member.model,
                        call.system,
                        call.prompt,
                        role,
                        payload,
                    )
                    adapted_system, adapted_prompt = wire[call.node_id]
                    # Qualification is for the exact fork recipe. Never silently
                    # downsize a qualified member; refuse before any reservation.
                    if (
                        output_budget(
                            route,
                            adapted_system,
                            adapted_prompt,
                            call.max_output_tokens,
                        )
                        < call.max_output_tokens
                    ):
                        raise CandidateNotStarted(
                            "Pinned context cannot fit the qualified fork recipe"
                        )
                    requests.append(
                        dict(
                            run_id=run_id,
                            node_id=call.node_id,
                            lease_token=fork_token,
                            episode_id=episode_id,
                            provider=call.member.provider,
                            model=call.member.model,
                            protocol=route.get("protocol"),
                            prompt_hash=content_hash([adapted_system, adapted_prompt]),
                            system=adapted_system,
                            prompt=adapted_prompt,
                            max_output_tokens=call.max_output_tokens,
                            timeout_seconds=min(120, self.budget_journal.policy.max_timeout_seconds)
                            if self.budget_journal
                            else 120,
                            role="adjudication" if call.slot == "join" else recipe.specialization,
                        )
                    )
                tickets = (
                    self.budget_journal.prepare_batch(context, tuple(requests))
                    if episode_id is not None and self.budget_journal is not None
                    else (None,) * len(calls)
                )

                def bound(call: ForkCall, ticket: Any) -> PreparedForkCall:
                    route = member_routes[call.slot]
                    adapted_system, adapted_prompt = wire[call.node_id]

                    def release() -> None:
                        if ticket is not None:
                            assert self.budget_journal is not None
                            self.budget_journal.uncertain(context, ticket)

                    def send() -> ForkReply:
                        started_at = time.monotonic()
                        invocation_started = False
                        try:
                            if ticket is not None:
                                assert self.budget_journal is not None
                                self.budget_journal.dispatch(context, ticket, fork_token)
                            invocation_started = True
                            answer, measured, finish = invoke(
                                route,
                                adapted_system,
                                adapted_prompt,
                                selection_options,
                                lambda _: None,
                                run_id,
                                cancellation_requested,
                            )
                            if ticket is not None:
                                assert self.budget_journal is not None
                                self.budget_journal.observe(
                                    context,
                                    ticket,
                                    measured,
                                    elapsed_ms=int((time.monotonic() - started_at) * 1000),
                                    rate_provider=call.member.provider,
                                    rate_model=call.member.model,
                                    role="adjudication"
                                    if call.slot == "join"
                                    else recipe.specialization,
                                )
                            if any(
                                type(measured.get(k)) is not int or measured[k] < 0 for k in usage
                            ):
                                raise InvalidInputError("Invalid fork provider usage")
                            with measured_lock:
                                measured_by_node[call.node_id] = measured
                            normalized = adapt_graph_output(
                                call.member.io_profile,
                                role,
                                answer,
                                finish_reason=finish,
                            )
                            emit(
                                "reasoning.fork.adapter_observed",
                                run_id=run_id,
                                node_id=call.node_id,
                                adapter=call.member.io_profile,
                                raw_sha256=content_hash(answer),
                                adapted_sha256=content_hash(normalized)
                                if normalized is not None
                                else None,
                                transformed=normalized is not None and normalized != answer,
                            )
                            return ForkReply(
                                normalized or "",
                                call.member.runtime_sha256,
                                measured["total_tokens"],
                                finish,
                            )
                        except Exception as error:
                            if (
                                invocation_started
                                and isinstance(error, ProviderAPIError)
                                and error.dispatched is False
                                and ticket is not None
                            ):
                                assert self.budget_journal is not None
                                self.budget_journal.confirmed_not_started(context, ticket)
                            else:
                                release()
                            raise

                    return PreparedForkCall(call, send, release)

                return tuple(
                    bound(call, ticket) for call, ticket in zip(calls, tickets, strict=True)
                )

            from potbot.controller.reasoning_result_contracts import (
                validate_reasoning_output,
            )

            def validate(text: str) -> bool:
                validate_reasoning_output(role, text, payload, strict_steering=False)
                return True

            executor = ReasoningForkExecutor(
                state_store,
                prepare=prepare,
                approve=lambda r, q: r == recipe and q == approval.qualification and current(),
                validate=validate,
            )
            try:
                answer = executor.execute(
                    actor=context,
                    run_id=run_id,
                    token=fork_token,
                    tree=tree,
                    recipe=recipe,
                    qualification=approval.qualification,
                    task=packet.user,
                    system=packet.system,
                    allowance=allowance,
                    parent_id=parent,
                    cancelled=cancellation_requested,
                )
            finally:
                for measured in measured_by_node.values():
                    invocations += 1
                    for key in usage:
                        usage[key] += measured[key]
            stopped()
            last_model_revision = tree.revision
            last_model = deployment.routes[-1]
            if final:
                on_text(answer)
            emit(
                "reasoning.fork.completed",
                run_id=run_id,
                role=role,
                recipe_sha256=recipe.digest,
                models=[member.model for member in (*recipe.branches, recipe.adjudicator)],
            )
            return answer

        def model_call(
            model: dict[str, Any],
            role: ReasoningRole,
            payload: dict[str, Any],
            parent: str | None,
            final: bool = False,
        ) -> str:
            # Synthesis must never send failed/unreceipted findings as
            # authoritative source material, even when a hypothesis claims success.
            if role == "synthesizer":
                from potbot.models.synthesis_projection import (
                    project_verified_synthesis,
                )

                payload = project_verified_synthesis(payload)
            # Reclassify the current node and its current context. The selector
            # returns only scoped, available, qualified alternatives in rank order.
            candidates = route_node(role, payload) if route_node else [model]
            if not candidates and route_forks is None:
                raise CapabilityUnavailableError("No qualified model for this reasoning node")
            completed_invalid = False
            for candidate in candidates[:8]:
                stopped()
                try:
                    return model_call_once(candidate, role, payload, parent, final)
                except CandidateNotStarted:
                    emit(
                        "reasoning.node.not_started",
                        run_id=run_id,
                        role=role,
                        model=candidate["model"],
                        provider=candidate["provider"],
                    )
                    if route_node is None:
                        raise
                except CompletedInvalidAnswer:
                    completed_invalid = True
                    emit(
                        "reasoning.node.invalid_answer",
                        run_id=run_id,
                        role=role,
                        model=candidate["model"],
                        provider=candidate["provider"],
                    )
                    if route_node is None:
                        raise
            if route_forks is not None:
                bound = min(
                    options["max_output_tokens"],
                    2048,
                    min(8192, max(1024, self.token_budget // 4)) // 2,
                )
                for fork in route_forks(role, payload, bound):
                    count = len(fork.approval.recipe.branches) + 1
                    if (
                        len(tree.nodes) + count > tree.max_nodes
                        or (tree.token_budget - tree.spent_tokens) // count
                        < fork.approval.recipe.max_output_tokens
                    ):
                        continue
                    # Only confirmed invalid replies may advance to another approved recipe.
                    try:
                        return model_fork(fork, role, payload, parent, final)
                    except (CompletedInvalidFork, CandidateNotStarted) as error:
                        completed_invalid |= isinstance(error, CompletedInvalidFork)
                        emit(
                            "reasoning.fork.invalid_answer",
                            run_id=run_id,
                            role=role,
                            recipe_sha256=fork.approval.recipe.digest,
                        )
            if completed_invalid:
                raise CompletedInvalidAnswer(
                    "No qualified candidate satisfied the node output contract"
                )
            raise InvalidInputError("No qualified candidate satisfied the node output contract")

        def steering_actor() -> Any:
            return (
                context
                if getattr(self.steering_inbox, "uses_context", False)
                else context.workspace_id
            )

        def drain_steering() -> bool:
            """Single-owner checkpoint: evaluate and respond to every queued input."""
            if public_scope is not None:
                if self.steering_inbox.pending(steering_actor(), run_id):
                    raise ScopeDeniedError(
                        "New private context is outside the prepared public test"
                    )
                return False
            changed = temporal.background() if temporal else False
            requests = (
                temporal.eligible()
                if temporal
                else self.steering_inbox.pending(steering_actor(), run_id)
            )
            for request in requests:
                stopped()
                emit(
                    "reasoning.steering.evaluating",
                    run_id=run_id,
                    prompt_id=request["id"],
                    task_revision=tree.revision,
                )
                proposals = [
                    {
                        "id": n.id,
                        "hypothesis": n.hypothesis,
                        "state": n.state,
                        "rejection_reason": n.rejection_reason,
                        "assessment": n.assessment,
                    }
                    for n in tree.nodes.values()
                    if n.role == "investigator"
                ]
                raw = model_call(
                    generators[0],
                    "steering_evaluator",
                    {
                        "steering_prompt": request["prompt"],
                        "task_revision": tree.revision,
                        "current_hypotheses": proposals,
                        "allowed_actions": [
                            "spawn_hypothesis",
                            "reopen_branch",
                            "no_change",
                            "needs_clarification",
                        ],
                    },
                    None,
                )
                candidate = parse_steering(raw)
                decision = candidate["decision"]
                branch_id = candidate["branch_id"]
                hypothesis = candidate["hypothesis"]
                # The model only proposes. Validate branch identity, capacity
                # and state before accepting any task-understanding revision.
                if decision == "reopen_branch" and (
                    branch_id not in tree.nodes
                    or tree.nodes[branch_id].role != "investigator"
                    or tree.nodes[branch_id].state not in {"rejected", "pruned"}
                ):
                    decision = "needs_clarification"
                    candidate["explanation"] = (
                        "The suggested branch is not a previously rejected investigation; "
                        "no branch was reopened."
                    )
                if decision == "spawn_hypothesis" and (
                    not hypothesis or len(tree.nodes) >= tree.max_nodes
                ):
                    decision = "needs_clarification"
                    candidate["explanation"] = (
                        "A valid new hypothesis or tree capacity is required."
                    )
                if decision == "spawn_hypothesis" and hypothesis:
                    if " ".join(hypothesis.casefold().split()) in seen:
                        decision = "no_change"
                        candidate["explanation"] = "This hypothesis is already under investigation."
                before = set(tree.nodes)
                item = tree.steer(
                    request["prompt"],
                    decision=decision,
                    explanation=candidate["explanation"],
                    branch_id=branch_id if decision == "reopen_branch" else None,
                    hypothesis=hypothesis if decision == "spawn_hypothesis" else None,
                    request_id=request["id"],
                )
                if decision == "spawn_hypothesis" and hypothesis:
                    created = (set(tree.nodes) - before).pop()
                    tree.nodes[created].role = "investigator"
                    tree.save()
                    hypotheses.append((Hypothesis(hypothesis, (), ()), "user-steering"))
                    hypothesis_revisions[hypothesis] = tree.revision
                    steered_nodes[hypothesis] = created
                    seen.add(" ".join(hypothesis.casefold().split()))
                    changed = True
                elif decision == "reopen_branch" and branch_id:
                    old = tree.nodes[branch_id]
                    # Do not replay a previously authorized external tool.
                    # Retain prior evidence for a fresh critic evaluation.
                    old_result = old.result or ""
                    old_receipts = tuple(old.evidence)
                    claim = tree.claim(branch_id)
                    if claim is None or claim.claim_token is None:
                        raise InvalidInputError("reopened branch cannot be claimed")
                    tree.finish(
                        branch_id,
                        claim.claim_token,
                        old_result,
                        tokens=0,
                        evidence=old_receipts,
                    )
                    changed = True
                decision_record = {
                    "decision": decision,
                    "explanation": candidate["explanation"],
                    "branch_id": branch_id,
                    "hypothesis": hypothesis,
                    "task_revision": item["revision"],
                }
                response = (
                    temporal.resolve(request, decision_record)
                    if temporal and "temporal_component" in request
                    else self.steering_inbox.resolve(
                        steering_actor(), run_id, request, decision_record
                    )
                )
                emit(
                    "reasoning.steering.responded",
                    run_id=run_id,
                    prompt_id=response["id"],
                    decision=decision,
                    task_revision=tree.revision,
                )
            return changed

        steered_nodes: dict[str, str] = {}
        lineage: dict[str, str] = {}
        for model in generators:
            drain_steering()
            output = model_call(
                model,
                "hypothesis_generator",
                {
                    "task_revision": tree.revision,
                    "registered_tools": list(gateway.available()),
                },
                None,
            )
            for item in parse_hypotheses(output):
                normalized = " ".join(item.hypothesis.casefold().split())
                if normalized in seen:
                    # A fresh proposal may replace an unexecuted stale plan
                    # after material user context changes. Identical titles
                    # alone do not make the old questions current.
                    if temporal is not None:
                        for index, (previous, _source) in enumerate(hypotheses):
                            if (
                                " ".join(previous.hypothesis.casefold().split()) == normalized
                                and hypothesis_revisions.get(previous.hypothesis, 0)
                                < last_model_revision
                            ):
                                hypotheses[index] = (
                                    item,
                                    f"{last_model['provider']}/{last_model['model']}",
                                )
                                hypothesis_revisions[item.hypothesis] = last_model_revision
                                break
                    emit(
                        "reasoning.hypothesis.duplicate",
                        run_id=run_id,
                        hypothesis_hash=content_hash(normalized),
                    )
                    continue
                seen.add(normalized)
                # Reserve capacity for an adaptive R6 expansion after R5 critique.
                initial_cap = (
                    max(2, self.max_hypotheses - 2) if self.max_rounds > 1 else self.max_hypotheses
                )
                if len(hypotheses) >= initial_cap:
                    break
                hypotheses.append((item, f"{last_model['provider']}/{last_model['model']}"))
                hypothesis_revisions[item.hypothesis] = last_model_revision

        drain_steering()
        investigation: list[dict[str, Any]] = []
        tool_calls = 0
        per_run_cache: dict[tuple[str, str], tuple[EvidenceFinding, ...]] = {}
        configured_channels = {t["channel"] for t in gateway.available()}
        investigated: set[str] = set()
        cursor = 0

        def investigate_pending() -> None:
            nonlocal cursor, tool_calls
            while cursor < len(hypotheses):
                drain_steering()
                item, model_id = hypotheses[cursor]
                cursor += 1
                if item.hypothesis in investigated:
                    continue
                investigated.add(item.hypothesis)
                stopped()
                if item.hypothesis in steered_nodes:
                    node = tree.nodes[steered_nodes[item.hypothesis]]
                else:
                    node = tree.add(
                        item.hypothesis,
                        parent_id=lineage.get(item.hypothesis),
                        model_id=model_id,
                        max_tokens=1,
                        role="investigator",
                    )
                claim = tree.claim(node.id)
                if claim is None or claim.claim_token is None:
                    raise InvalidInputError("evidence node could not be claimed")
                records: list[dict[str, Any]] = []
                # Each branch has at most three questions; the gateway dispatches
                # only explicitly registered, host-authorized tools.
                for question_record in item.questions[:3]:
                    channel, question = question_record.channel, question_record.query
                    stopped()
                    if temporal is not None:
                        temporal.background()
                        stopped()
                        if (
                            node.revision != tree.revision
                            or hypothesis_revisions.get(item.hypothesis, node.revision)
                            != tree.revision
                        ):
                            records.append(
                                {
                                    "channel": channel,
                                    "status": "context_reassessment_required",
                                }
                            )
                            continue
                    if tool_calls >= self.max_tool_calls:
                        records.append({"channel": channel, "status": "budget_limited"})
                        continue
                    if channel not in configured_channels:
                        records.append({"channel": channel, "status": "unavailable"})
                        continue
                    cache_key = (channel, question.casefold().strip())
                    if cache_key in per_run_cache:
                        found = per_run_cache[cache_key]
                        records.append(
                            {
                                "channel": channel,
                                "status": "completed",
                                "reused": True,
                                "findings": [entry.to_dict() for entry in found],
                            }
                        )
                        continue
                    if not gateway.supports_query(channel, question):
                        records.append({"channel": channel, "status": "unavailable"})
                        continue
                    tool_calls += 1
                    emit(
                        "reasoning.evidence.started",
                        run_id=run_id,
                        node_id=node.id,
                        channel=channel,
                        query_hash=content_hash(question),
                    )
                    # An exception here leaves an indeterminate node on recovery;
                    # never retry an uncertain external action automatically.
                    evidence_dispatch = None
                    try:
                        if temporal is not None:
                            assert state_store is not None and lease_token is not None
                            evidence_dispatch = state_store.begin_dispatch(
                                context,
                                run_id,
                                lease_token,
                                node_id=node.id,
                                kind="evidence",
                                context_epoch=tree.context_epoch,
                            )
                        found = gateway.search(
                            channel=channel, query=question, run_id=run_id, limit=3
                        )
                    except ReasoningContextChanged:
                        # No admitted effect occurred. A later model must
                        # reassess this query with the new context.
                        assert temporal is not None
                        temporal.background()
                        records.append(
                            {
                                "channel": channel,
                                "status": "context_reassessment_required",
                            }
                        )
                        continue
                    except Exception:
                        if evidence_dispatch is not None:
                            assert state_store is not None and lease_token is not None
                            state_store.finish_dispatch(
                                context,
                                run_id,
                                lease_token,
                                evidence_dispatch,
                                outcome="indeterminate",
                            )
                        if temporal is not None:
                            temporal.check_interrupt()
                        raise
                    if evidence_dispatch is not None:
                        assert state_store is not None and lease_token is not None
                        state_store.finish_dispatch(
                            context,
                            run_id,
                            lease_token,
                            evidence_dispatch,
                            outcome="completed",
                        )
                    per_run_cache[cache_key] = found
                    records.append(
                        {
                            "channel": channel,
                            "status": "completed",
                            "findings": [entry.to_dict() for entry in found],
                        }
                    )
                    emit(
                        "reasoning.evidence.completed",
                        run_id=run_id,
                        node_id=node.id,
                        channel=channel,
                        count=len(found),
                    )
                receipts = tuple(
                    result["receipt_ref"]
                    for record in records
                    for result in record.get("findings", [])
                )
                tree.finish(
                    node.id,
                    claim.claim_token,
                    json.dumps({"investigation": records}, sort_keys=True),
                    tokens=0,
                    evidence=receipts,
                )
                investigation.append(
                    {
                        "hypothesis": item.hypothesis,
                        "assumptions": list(item.assumptions),
                        "investigation": records,
                        "node_id": node.id,
                        "proposal_revision": hypothesis_revisions.get(
                            item.hypothesis, node.revision
                        ),
                    }
                )

        investigate_pending()
        emit(
            "reasoning.investigation.complete",
            run_id=run_id,
            branches=len(investigation),
            tool_calls=tool_calls,
            missing_channels=sorted(_CHANNELS - configured_channels),
        )

        def evaluate() -> list[dict[str, Any]]:
            if not investigation:
                raise InvalidInputError("no evidence branches to evaluate")
            # Independent provider where available, otherwise a distinct model.
            critic = next(
                (model for model in preferred if model["provider"] != generators[0]["provider"]),
                generators[-1],
            )
            raw = model_call(
                critic,
                "critic",
                {
                    "branches": investigation,
                    "task_revision": tree.revision,
                    "rule": "Evidence requires source_sha256 and admitted tool receipt.",
                },
                None,
            )
            eligible = [
                branch
                for branch in investigation
                if tree.nodes[branch["node_id"]].state == "completed"
            ]
            critiques = parse_critiques(raw, {b["node_id"] for b in investigation})
            ranked = rank_branches(eligible, critiques, beam_width=2)
            for branch in ranked:
                node = tree.nodes[branch["node_id"]]
                if node.state == "pruned":
                    # Historical pruning remains visible; steering may reopen.
                    continue
                if node.state == "completed":
                    tree.assess(
                        node.id,
                        {
                            "score": branch["score"],
                            "evidence_count": branch["evidence_count"],
                            "critique": branch["critique"],
                        },
                    )
                    if not branch["selected"]:
                        tree.prune(node.id, "outside R5 evidence-weighted beam")
            emit(
                "reasoning.branches.ranked",
                run_id=run_id,
                ranked=[
                    {
                        "node_id": item["node_id"],
                        "score": item["score"],
                        "selected": item["selected"],
                    }
                    for item in ranked
                ],
            )
            return [item for item in ranked if item["selected"]]

        drain_steering()
        investigate_pending()
        selected = evaluate()
        changed_after_critique = drain_steering()
        investigate_pending()
        # Steering arriving while the critic executes triggers an additional
        # evaluation at the next checkpoint. Reopened branches retain receipts.
        if changed_after_critique:
            selected = evaluate()
        # R6: bounded evidence-guided recursive expansion. The critic selects
        # which branches deserve another look; the generator may only propose
        # typed hypotheses, never authorize an external Cog invocation.
        for round_number in range(1, self.max_rounds):
            stopped()
            if len(hypotheses) >= self.max_hypotheses or not selected:
                break
            added = 0
            expansion_invalid = False
            available = self.max_hypotheses - len(hypotheses)
            for source in selected[:2]:
                if added >= available:
                    break
                parent = source["node_id"]
                # Depth and cost gates are checked before creating new nodes.
                if tree.depth(parent) >= tree.max_depth - 1:
                    continue
                model = preferred[(round_number + added) % len(preferred)]
                try:
                    raw = model_call(
                        model,
                        "hypothesis_generator",
                        {
                            "round": round_number,
                            "focus_branch": source,
                            "instruction": "Propose falsifiable refinements or alternatives to this branch, not repetitions.",
                            "existing_hypotheses": list(seen)[: self.max_hypotheses],
                            "task_revision": tree.revision,
                        },
                        parent,
                    )
                except CompletedInvalidAnswer:
                    # This is optional research after a successful critique.
                    # Rejected output has already been accounted for and cannot
                    # enter synthesis. Do not swallow uncertain dispatch, stale
                    # context or absent required qualifications.
                    expansion_invalid = True
                    emit(
                        "reasoning.branches.expansion_skipped",
                        run_id=run_id,
                        round=round_number,
                        parent_id=parent,
                        reason="completed_invalid_answer",
                    )
                    break
                for hypothesis in parse_hypotheses(raw):
                    normalized = " ".join(hypothesis.hypothesis.casefold().split())
                    if normalized in seen or added >= available:
                        continue
                    seen.add(normalized)
                    hypotheses.append(
                        (hypothesis, f"{last_model['provider']}/{last_model['model']}")
                    )
                    hypothesis_revisions[hypothesis.hypothesis] = last_model_revision
                    lineage[hypothesis.hypothesis] = parent
                    added += 1
            if not added:
                break
            emit(
                "reasoning.branches.expanded",
                run_id=run_id,
                round=round_number,
                created=added,
            )
            investigate_pending()
            selected = evaluate()
            if drain_steering():
                investigate_pending()
                selected = evaluate()
            if expansion_invalid:
                break
        synthesis_model = generators[-1]
        last_revision = tree.revision
        answer = model_call(
            synthesis_model,
            "synthesizer",
            {
                "branches": selected,
                "available_evidence_tools": list(gateway.available()),
                "verified_scope": "Only findings with source digests and execution receipts are tool evidence.",
            },
            None,
        )
        self.steering_inbox.seal(steering_actor(), run_id)
        if drain_steering() and tree.revision != last_revision:
            investigate_pending()
            # A user message arriving during synthesis must influence the
            # final answer, rather than being silently lost on completion.
            selected = evaluate()
            answer = model_call(
                synthesis_model,
                "synthesizer",
                {
                    "branches": selected,
                    "task_revision": tree.revision,
                    "verified_scope": "Only independently receipted sources count as evidence.",
                },
                None,
            )
        try:
            stopped()
            tree.close("completed")
        except ReasoningDispatchInterrupted:
            if temporal is not None:
                temporal.check_interrupt()
            raise
        # Buffer synthesis until steering has been addressed; streamed deltas
        # cannot be retracted after the task-understanding revision changes.
        for offset in range(0, len(answer), 512):
            on_text(answer[offset : offset + 512])
        return InvestigationResult(
            answer,
            usage,
            "stop",
            last_model["provider"],
            invocations,
            tree_path,
            "executed"
            if (tool_calls and (not gateway.local_only or any(per_run_cache.values())))
            else "unavailable",
        )


def canonical_cog_search_tool(*, runtime: Any, channel: SearchChannel) -> RegisteredEvidenceTool:
    """Bind the installed, admitted SYN search Cog to R4 evidence collection.

    The host must have constructed ToolContractRuntime.from_workspace with
    provisioned actor, sealed SYN snapshot, approved corpus, and admission hook.
    This adapter never executes an unregistered model-supplied command.
    """
    import asyncio
    from uuid import uuid4

    from potbot.cogs.contracts import CogRunContext, TypedCogValue
    from potbot.cogs.registry import BoundCogRegistry
    from potbot.cogs.tool_contracts import SEARCH

    registry = BoundCogRegistry.tool_contracts()

    def admitted_lookup(*, query: str, limit: int, run_id: str) -> tuple[EvidenceFinding, ...]:
        invocation = uuid4()
        scope = CogRunContext(
            registry.snapshot.fingerprint,
            runtime.task_revision,
            runtime.repository_state,
            invocation,
        )
        outcome = asyncio.run(
            registry.invoke(
                str(SEARCH.cog_ref),
                TypedCogValue(
                    SEARCH.input_type_ref,
                    {"schema_version": 1, "text": query, "limit": limit},
                ),
                scope,
                controller=runtime,
            )
        )
        items = outcome.value.value["items"]
        if not isinstance(items, list):
            raise InvalidInputError("Cog returned a malformed search result")
        return tuple(
            EvidenceFinding(
                source_ref=item["id"],
                source_sha256=item["source_sha256"],
                excerpt=item["text"],
                receipt_ref="sha256:" + outcome.receipt.fingerprint,
            )
            for item in items
        )

    return RegisteredEvidenceTool(
        "potbot.cog.contract-search.v1", channel, SEARCH.cog_type_ref, admitted_lookup
    )
