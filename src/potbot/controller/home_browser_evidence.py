"""One-shot Home reasoning authorization for an already admitted agent browser.

The operator supplies a grant through trusted launcher configuration, not a chat
message, model answer or HTTP request. All browser observation work uses the
existing sealed OBSERVE Cog and its normal durable execution journal.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from potbot import __version__
from potbot.cogs.browser import ACT, OBSERVE
from potbot.cogs.contracts import CogRunContext, CogSignature, TypedCogValue
from potbot.cogs.registry import BoundCogRegistry
from potbot.controller.browser_cogs import BrowserControlService
from potbot.controller.execution_cogs import ExecutionCogRuntime
from potbot.controller.public_home_test_scope import PublicHomeTestScope
from potbot.controller.reasoning_investigation import (
    EvidenceFinding,
    EvidenceGateway,
    RegisteredEvidenceTool,
)
from potbot.controller.reasoning_runtime import PostgresReasoningStore
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError, StateMismatchError
from potbot.domain.serialization import content_hash
from potbot.models.hosted_policy import HostedPolicy
from potbot.tools.execution_contracts import ExecutionPolicy, digest, identifier
from potbot.tools.home_browser_bridge import (
    HomeBrowserTransport,
    public_title,
    public_url,
)
from potbot.tools.repository import RepositoryStateStore

QUERY = "verify approved browser display URL"


@dataclass(frozen=True)
class HomeBrowserGrant:
    grant_id: UUID
    actor: WorkspaceContext
    agent_id: UUID
    session_id: str
    lease_token: str = field(repr=False)
    snapshot_id: UUID
    repository_state_id: UUID
    task_revision_id: UUID
    task_sha256: str
    expected_display_url: str
    expires_unix: int
    expected_title: str | None = None
    navigation_receipt_sha256: str | None = None
    public_test_scope: PublicHomeTestScope | None = None

    @classmethod
    def parse(cls, text: str, actor: WorkspaceContext) -> HomeBrowserGrant:
        def pairs(values: list[tuple[str, Any]]) -> dict[str, Any]:
            result: dict[str, Any] = {}
            for k, v in values:
                if k in result:
                    raise ValueError()
                result[k] = v
            return result

        try:
            if len(text.encode()) > 16384:
                raise ValueError()
            obj = json.loads(text, object_pairs_hook=pairs)
            if (
                isinstance(obj, dict)
                and obj.get("schema") == "potbot-home-browser-grant/v1"
                and len(text.encode()) > 4096
            ):
                raise ValueError()
            if (
                not isinstance(obj, dict)
                or set(obj)
                != (
                    {
                        "schema",
                        "grant_id",
                        "workspace_id",
                        "principal_id",
                        "agent_id",
                        "session_id",
                        "lease_token",
                        "snapshot_id",
                        "repository_state_id",
                        "task_revision_id",
                        "task_sha256",
                        "expected_display_url",
                        "expires_unix",
                        "expected_title",
                        "navigation_receipt_sha256",
                    }
                    | (
                        {"public_test_scope"}
                        if obj.get("schema") == "potbot-home-browser-grant/v2"
                        else set()
                    )
                )
                or obj["schema"]
                not in {"potbot-home-browser-grant/v1", "potbot-home-browser-grant/v2"}
            ):
                raise ValueError()
            if (
                identifier(obj["workspace_id"]) != actor.workspace_id
                or identifier(obj["principal_id"]) != actor.principal_id
            ):
                raise ValueError()
            from potbot.tools.browser_cog_contracts import SESSION_ID

            if (
                not isinstance(obj["session_id"], str)
                or not SESSION_ID.fullmatch(obj["session_id"])
                or not isinstance(obj["lease_token"], str)
                or not 32 <= len(obj["lease_token"]) <= 128
                or any(ord(c) < 33 for c in obj["lease_token"])
                or type(obj["expires_unix"]) is not int
                or obj["expires_unix"] > time.time() + 300
            ):
                raise ValueError()
            return cls(
                identifier(obj["grant_id"]),
                actor,
                identifier(obj["agent_id"]),
                obj["session_id"],
                obj["lease_token"],
                identifier(obj["snapshot_id"]),
                identifier(obj["repository_state_id"]),
                identifier(obj["task_revision_id"]),
                digest(obj["task_sha256"]),
                public_url(obj["expected_display_url"]),
                obj["expires_unix"],
                public_title(obj["expected_title"]),
                digest(obj["navigation_receipt_sha256"])
                if obj["navigation_receipt_sha256"] is not None
                else None,
                PublicHomeTestScope.parse(
                    obj["public_test_scope"],
                    actor,
                    identifier(obj["grant_id"]),
                    digest(obj["task_sha256"]),
                    obj["expires_unix"],
                )
                if obj["schema"] == "potbot-home-browser-grant/v2"
                else None,
            )
        except (ValueError, TypeError, KeyError, InvalidInputError, ScopeDeniedError):
            raise ScopeDeniedError("Home browser grant configuration is invalid") from None


class HomeBrowserEvidence:
    """A per-run gateway factory, no global session or model-controlled grant."""

    def __init__(
        self,
        *,
        grant: HomeBrowserGrant,
        database: Any,
        artifacts: Any,
        reasoning_root: Path,
        transport: HomeBrowserTransport,
        still_granted: Callable[[], bool] = lambda: True,
    ) -> None:
        if (
            transport.workspace_id != grant.actor.workspace_id
            or transport.principal_id != grant.actor.principal_id
            or transport.agent_id != grant.agent_id
            or transport.session != grant.session_id
            or transport.expected != grant.expected_display_url
            or transport.expected_title != grant.expected_title
        ):
            raise ScopeDeniedError("browser transport differs from operator grant")
        self.grant, self.db, self.artifacts, self.transport = (
            grant,
            database,
            artifacts,
            transport,
        )
        self.claim = (
            Path(reasoning_root)
            / str(grant.actor.workspace_id)
            / ("browser-grant-" + grant.grant_id.hex + ".used")
        )
        self.store = PostgresReasoningStore(database)
        self.still_granted = still_granted

    def __call__(self, actor: WorkspaceContext, run_id: str, task: str) -> EvidenceGateway:
        grant = self.grant
        if (
            actor != grant.actor
            or hashlib.sha256(task.encode()).hexdigest() != grant.task_sha256
            or time.time() >= grant.expires_unix
            or self.claim.exists()
            or self.transport.fenced
            or not self.still_granted()
        ):
            return EvidenceGateway()

        if not self.transport.available():
            if grant.public_test_scope is not None:
                raise ScopeDeniedError("Prepared public test browser is unavailable")
            return EvidenceGateway(local_only=True)

        registry = BoundCogRegistry.browser()
        source = TypedCogValue(
            OBSERVE.input_type_ref,
            {
                "schema_version": 1,
                "session_id": grant.session_id,
                "command": {"op": "state"},
            },
        )
        authorization = content_hash(
            {
                "grant_id": str(grant.grant_id),
                "run_id": run_id,
                "task_sha256": grant.task_sha256,
                "expected_display_url": grant.expected_display_url,
                "expected_title": grant.expected_title,
                "navigation_receipt_sha256": grant.navigation_receipt_sha256,
                "session_id": grant.session_id,
                "agent_id": str(grant.agent_id),
                "expires_unix": grant.expires_unix,
                "cog_binding": OBSERVE.binding_hash,
                **(
                    {"public_test_scope_sha256": grant.public_test_scope.fingerprint}
                    if grant.public_test_scope
                    else {}
                ),
            }
        )
        state = RepositoryStateStore(self.db, self.artifacts).get(actor, grant.repository_state_id)
        policy = ExecutionPolicy(
            authorization,
            registry.snapshot.fingerprint,
            state["content_digest"],
            __version__,
            approval_receipt_hash=authorization,
        )
        service = BrowserControlService(
            actor=actor,
            apps=self.transport,
            artifacts=self.artifacts,
            policy=policy,
            approved_sessions=(grant.session_id,),
        )
        invocation = uuid4()
        scope = CogRunContext(
            registry.snapshot.fingerprint,
            grant.task_revision_id,
            grant.repository_state_id,
            invocation,
        )
        used = False

        def admit(signature: CogSignature, value: TypedCogValue, selected: CogRunContext) -> None:
            row = self.store.inspect(actor, run_id)
            active = row["active_dispatch_id"]
            with self.db.transaction(actor) as conn:
                dispatch = (
                    conn.execute(
                        "SELECT kind,status FROM reasoning_runtime_dispatches WHERE workspace_id=%s AND run_id=%s AND id=%s",
                        (actor.workspace_id, UUID(hex=run_id), active),
                    ).fetchone()
                    if active
                    else None
                )
            if (
                not used
                or time.time() >= grant.expires_unix
                or self.transport.fenced
                or not self.still_granted()
                or signature != OBSERVE
                or value.fingerprint != source.fingerprint
                or selected != scope
                or row["state"] != "running"
                or dispatch is None
                or dispatch["kind"] != "evidence"
                or dispatch["status"] != "dispatched"
                or row["interrupt_requested"]
            ):
                raise ScopeDeniedError("Home browser admission is no longer active")

        runtime = ExecutionCogRuntime(
            database=self.db,
            artifacts=self.artifacts,
            actor=actor,
            snapshot_id=grant.snapshot_id,
            task_revision_id=grant.task_revision_id,
            repository_state_id=grant.repository_state_id,
            emitter_run_id=UUID(hex=run_id),
            policy=policy,
            operations=(),
            admit=admit,
            browser_service=service,
        )

        def invoke(*, query: str, limit: int, run_id: str) -> tuple[EvidenceFinding, ...]:
            nonlocal used
            if query.strip().casefold() != QUERY.casefold():
                return ()
            if used or time.time() >= grant.expires_unix or self.transport.fenced:
                return ()
            if UUID(hex=run_id) != runtime.emitter:
                raise ScopeDeniedError("browser evidence belongs to another reasoning run")
            # Durable, one-use write-before-dispatch; a crash or failed receipt
            # consumes this grant. It is never silently replayed after restart.
            self.claim.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                fd = os.open(self.claim, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                return ()
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(authorization + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            if os.name == "posix":
                directory = os.open(self.claim.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            used = True
            try:
                outcome = asyncio.run(
                    registry.invoke(str(OBSERVE.cog_ref), source, scope, controller=runtime)
                )
                receipt = outcome.value.value
                if (
                    outcome.receipt.invocation_id != invocation
                    or outcome.receipt.cog_ref != str(OBSERVE.cog_ref)
                    or outcome.receipt.scope_hash is None
                    or receipt.get("status") != "recorded"
                    or receipt.get("preview") is not None
                    or receipt.get("session_id") != grant.session_id
                    or receipt.get("kind") != "observation"
                ):
                    raise StateMismatchError("browser Cog omitted a scoped observation receipt")
                manifest_id = UUID(receipt["manifest_artifact_id"])
                observation_id = UUID(receipt["observation_artifact_id"])
                for identity, key in (
                    (manifest_id, "manifest_sha256"),
                    (observation_id, "observation_sha256"),
                ):
                    raw = self.artifacts.read(actor, identity)
                    if hashlib.sha256(raw).hexdigest() != receipt[key]:
                        raise StateMismatchError("browser evidence bytes changed")
                observation = json.loads(self.artifacts.read(actor, observation_id))
                manifest = json.loads(self.artifacts.read(actor, manifest_id))
                if (
                    manifest.get("invocation_id") != str(invocation)
                    or manifest.get("policy_sha256") != policy.fingerprint
                    or manifest.get("observation")
                    != {
                        "id": str(observation_id),
                        "sha256": receipt["observation_sha256"],
                    }
                    or not isinstance(observation, dict)
                    or set(observation) != {"display_url_matches", "verified_title"}
                    or (
                        observation["verified_title"] is not None
                        and (
                            not observation["display_url_matches"]
                            or observation["verified_title"] != grant.expected_title
                        )
                    )
                    or type(observation["display_url_matches"]) is not bool
                ):
                    raise StateMismatchError("browser observation receipt is invalid")
            except Exception:
                try:
                    service.fence_invocation(invocation)
                except Exception:
                    pass
                raise
            match = observation["display_url_matches"]
            # The host retains private receipts. A specifically prepared hosted test
            # gets only the sanitized observation, an opaque public source alias,
            # and real observation/receipt digests, never workspace artifact IDs.
            return (
                EvidenceFinding(
                    "public-browser-observation"
                    if grant.public_test_scope
                    else "artifact:" + str(manifest_id),
                    receipt["observation_sha256"]
                    if grant.public_test_scope
                    else receipt["manifest_sha256"],
                    (
                        "The browser's sanitized display URL matched the operator-approved public target."
                        if match
                        else "The browser's sanitized display URL did not match the operator-approved public target."
                    )
                    + (
                        f" Verified operator-pinned public title: {observation['verified_title']}."
                        if observation["verified_title"] is not None
                        else " No title was verified."
                    )
                    + " No page content, login, download, or external effect was verified.",
                    "sha256:" + outcome.receipt.fingerprint,
                ),
            )

        hosted_claim = self.claim.with_suffix(".hosted-used")

        def claim_public_test() -> bool:
            if grant.public_test_scope is None or not self.still_granted():
                return False
            hosted_claim.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                fd = os.open(hosted_claim, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                return False
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(run_id + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            if os.name == "posix":
                directory = os.open(
                    hosted_claim.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                )
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            return True

        return EvidenceGateway(
            (
                RegisteredEvidenceTool(
                    "potbot.browser.observe.v1",
                    "external_tools",
                    OBSERVE.cog_type_ref,
                    invoke,
                    query_hint=QUERY,
                    public_test_projection=grant.public_test_scope is not None,
                    ready=lambda: (
                        not used
                        and not self.claim.exists()
                        and not self.transport.fenced
                        and time.time() < grant.expires_unix
                        and self.still_granted()
                    ),
                ),
            ),
            local_only=grant.public_test_scope is None,
            public_test_scope=grant.public_test_scope,
            public_test_current=self.still_granted,
            public_test_claim=claim_public_test,
        )


class HomeBrowserGrantLoader:
    """Trusted, hot-reloadable grant file; edits or removal revoke its authority."""

    def __init__(
        self,
        *,
        path: Path,
        actor: WorkspaceContext,
        database: Any,
        artifacts: Any,
        reasoning_root: Path,
        service_token: str,
        public_test_policy: HostedPolicy | None = None,
    ) -> None:
        if not path.is_absolute() or not isinstance(service_token, str) or len(service_token) < 32:
            raise ScopeDeniedError("Home browser grant source must be private and explicit")
        self.path, self.actor, self.db, self.artifacts = (
            path,
            actor,
            database,
            artifacts,
        )
        self.root, self._token = reasoning_root, service_token
        self._setup_lock = threading.RLock()
        self.public_test_policy = public_test_policy

    def _read(self) -> HomeBrowserGrant | None:
        try:
            parent = self.path.parent.lstat()
            if (
                not stat.S_ISDIR(parent.st_mode)
                or self.path.parent.is_symlink()
                or getattr(parent, "st_file_attributes", 0) & 0x400
            ):
                return None
            if os.name == "posix" and (parent.st_uid != os.getuid() or parent.st_mode & 0o077):
                return None
            before = self.path.lstat()
            if (
                not stat.S_ISREG(before.st_mode)
                or self.path.is_symlink()
                or getattr(before, "st_file_attributes", 0) & 0x400
            ):
                return None
            if os.name == "posix" and (before.st_uid != os.getuid() or before.st_mode & 0o077):
                return None
            with self.path.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                    return None
                raw = stream.read(16385 if self.public_test_policy is not None else 4097)
            if len(raw) > (16384 if self.public_test_policy is not None else 4096):
                return None
            grant = HomeBrowserGrant.parse(raw.decode("utf-8"), self.actor)
            if grant.public_test_scope is not None:
                if self.public_test_policy is None:
                    return None
                grant.public_test_scope.confined_policy(self.public_test_policy)
            return grant
        except (OSError, UnicodeError, ScopeDeniedError):
            return None

    def __call__(self, actor: WorkspaceContext, run_id: str, task: str) -> EvidenceGateway:
        if actor != self.actor:
            return EvidenceGateway()
        grant = self._read()
        if grant is None or grant.expires_unix <= time.time():
            return EvidenceGateway()
        transport = HomeBrowserTransport(
            workspace_id=actor.workspace_id,
            principal_id=actor.principal_id,
            agent_id=grant.agent_id,
            session=grant.session_id,
            lease=grant.lease_token,
            expected=grant.expected_display_url,
            service_token=self._token,
            expected_title=grant.expected_title,
        )
        return HomeBrowserEvidence(
            grant=grant,
            database=self.db,
            artifacts=self.artifacts,
            reasoning_root=self.root,
            transport=transport,
            still_granted=lambda: self._read() == grant,
        )(actor, run_id, task)

    def prepare(
        self,
        actor: WorkspaceContext,
        command: dict[str, Any],
        setup_token: str,
        authorize: Callable[[str | None], None],
    ) -> dict[str, Any]:
        """One explicit local operator action: allocate, typed ACT, publish private grant."""
        import httpx
        from potbot.core_runtime import XPRA_PORT
        from potbot.domain.errors import IndeterminateExecutionError
        from potbot.domain.syn import SynSnapshot
        from potbot.semantics.service import SynService

        authorize(setup_token)
        if (
            actor != self.actor
            or set(command)
            != (
                {
                    "confirm",
                    "grant_id",
                    "agent_id",
                    "snapshot_id",
                    "repository_state_id",
                    "task_revision_id",
                    "task_sha256",
                    "expected_display_url",
                    "expected_title",
                }
                | ({"public_test_scope"} if "public_test_scope" in command else set())
            )
            or command["confirm"] is not True
        ):
            raise ScopeDeniedError("Exact confirmed Home browser setup required")
        gid, agent = identifier(command["grant_id"]), identifier(command["agent_id"])
        snapshot, repo, task = (
            identifier(command[k])
            for k in ("snapshot_id", "repository_state_id", "task_revision_id")
        )
        task_hash = digest(command["task_sha256"])
        if "public_test_scope" in command:
            if self.public_test_policy is None:
                raise ScopeDeniedError(
                    "Scoped public hosted Home dispatch service is not installed"
                )
            prepared = PublicHomeTestScope.parse(
                command["public_test_scope"], actor, gid, task_hash, int(time.time()) + 300
            )
            prepared.confined_policy(self.public_test_policy)
        expected, title = (
            public_url(command["expected_display_url"]),
            public_title(command["expected_title"]),
        )
        registry = BoundCogRegistry.browser()
        state = RepositoryStateStore(self.db, self.artifacts).get(actor, repo)
        with self.db.transaction(actor) as conn:
            sealed = SynService._snapshot(conn, actor, snapshot)
        imported = SynSnapshot.from_dict(
            json.loads(self.artifacts.read(actor, sealed["artifact_id"]))["source"]
        )
        if (
            imported.fingerprint != registry.snapshot.fingerprint
            or sealed["source_hash"] != imported.fingerprint
        ):
            raise ScopeDeniedError("Home browser setup requires its exact sealed Cog catalogue")
        with self._setup_lock:
            old = self._read()
            if old is not None and old.expires_unix > time.time():
                claimed = (
                    self.root
                    / str(actor.workspace_id)
                    / ("browser-grant-" + old.grant_id.hex + ".used")
                )
                if not claimed.exists():
                    raise ScopeDeniedError("An unconsumed Home browser grant already exists")
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if self.path.parent.is_symlink() or self.path.is_symlink():
                raise ScopeDeniedError("Home browser grant storage is not private")
            if os.name == "posix" and (
                self.path.parent.stat().st_uid != os.getuid()
                or self.path.parent.stat().st_mode & 0o077
            ):
                raise ScopeDeniedError("Home browser grant directory is not owner-only")
            marker = self.root / str(actor.workspace_id) / ("browser-prepare-" + gid.hex + ".used")
            marker.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                raise ScopeDeniedError(
                    "Home browser setup already attempted; reconcile before a new grant"
                ) from None
            with os.fdopen(fd, "w") as stream:
                stream.write(content_hash(command))
                stream.flush()
                os.fsync(stream.fileno())
            if os.name == "posix":
                fd = os.open(marker.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            transport = None
            try:
                response = httpx.post(
                    f"http://127.0.0.1:{XPRA_PORT}/v1/xpra/home-browser/prepare",
                    json={
                        "confirm": True,
                        "grant_id": str(gid),
                        "workspace_id": str(actor.workspace_id),
                        "principal_id": str(actor.principal_id),
                        "agent_id": str(agent),
                        "expected_display_url": expected,
                    },
                    headers={
                        "Authorization": "Bearer " + self._token,
                        "X-Potbot-Setup-Token": setup_token,
                    },
                    timeout=35,
                    follow_redirects=False,
                    trust_env=False,
                )
                if response.status_code != 200 or len(response.content) > 4096:
                    raise StateMismatchError("Operator browser allocation not confirmed")
                allocation = response.json()
                if allocation.get("workspace_id") != str(actor.workspace_id):
                    raise StateMismatchError("Operator browser allocation differs from actor")
                row = allocation["result"]
                if (
                    set(row) != {"session_id", "lease_token", "expires_unix"}
                    or type(row["expires_unix"]) is not int
                    or not time.time() < row["expires_unix"] <= time.time() + 300
                ):
                    raise StateMismatchError("Operator browser allocation receipt invalid")
                transport = HomeBrowserTransport(
                    workspace_id=actor.workspace_id,
                    principal_id=actor.principal_id,
                    agent_id=agent,
                    session=row["session_id"],
                    lease=row["lease_token"],
                    expected=expected,
                    expected_title=title,
                    service_token=self._token,
                    grant_id=gid,
                    setup_token=setup_token,
                )
                authorization = content_hash({**command, "session_id": row["session_id"]})
                policy = ExecutionPolicy(
                    authorization,
                    registry.snapshot.fingerprint,
                    state["content_digest"],
                    __version__,
                    approval_receipt_hash=authorization,
                )
                service = BrowserControlService(
                    actor=actor,
                    apps=transport,
                    artifacts=self.artifacts,
                    policy=policy,
                    approved_sessions=(row["session_id"],),
                )
                src = TypedCogValue(
                    ACT.input_type_ref,
                    {
                        "schema_version": 1,
                        "session_id": row["session_id"],
                        "command": {"op": "navigate", "url": expected},
                    },
                )
                scope = CogRunContext(registry.snapshot.fingerprint, task, repo, uuid4())

                def admit(
                    signature: CogSignature,
                    value: TypedCogValue,
                    selected: CogRunContext,
                ) -> None:
                    authorize(setup_token)
                    if (
                        signature != ACT
                        or value.fingerprint != src.fingerprint
                        or selected != scope
                        or time.time() >= row["expires_unix"]
                    ):
                        raise ScopeDeniedError("Operator navigation scope ended")

                runtime = ExecutionCogRuntime(
                    database=self.db,
                    artifacts=self.artifacts,
                    actor=actor,
                    snapshot_id=snapshot,
                    task_revision_id=task,
                    repository_state_id=repo,
                    emitter_run_id=gid,
                    policy=policy,
                    operations=(),
                    admit=admit,
                    browser_service=service,
                )
                result = asyncio.run(
                    registry.invoke(str(ACT.cog_ref), src, scope, controller=runtime)
                )
                receipt = result.value.value
                if (
                    result.receipt.invocation_id != scope.invocation_id
                    or result.receipt.scope_hash is None
                    or receipt.get("kind") != "action"
                    or receipt.get("preview") is not None
                ):
                    raise StateMismatchError("Setup navigation omitted a typed Cog receipt")
                observation = self.artifacts.read(actor, UUID(receipt["observation_artifact_id"]))
                manifest = self.artifacts.read(actor, UUID(receipt["manifest_artifact_id"]))
                if (
                    hashlib.sha256(observation).hexdigest() != receipt["observation_sha256"]
                    or hashlib.sha256(manifest).hexdigest() != receipt["manifest_sha256"]
                    or json.loads(manifest).get("invocation_id") != str(scope.invocation_id)
                    or json.loads(manifest).get("policy_sha256") != policy.fingerprint
                    or json.loads(manifest).get("kind") != "action"
                    or json.loads(manifest).get("observation")
                    != {
                        "id": receipt["observation_artifact_id"],
                        "sha256": receipt["observation_sha256"],
                    }
                    or json.loads(observation)
                    != {"navigation_returned": True, "display_url_matches": True}
                ):
                    raise StateMismatchError("Setup navigation destination not confirmed")
                authorize(setup_token)
                doc = {
                    "schema": "potbot-home-browser-grant/v2"
                    if "public_test_scope" in command
                    else "potbot-home-browser-grant/v1",
                    **(
                        {"public_test_scope": command["public_test_scope"]}
                        if "public_test_scope" in command
                        else {}
                    ),
                    "grant_id": str(gid),
                    "workspace_id": str(actor.workspace_id),
                    "principal_id": str(actor.principal_id),
                    "agent_id": str(agent),
                    "session_id": row["session_id"],
                    "lease_token": row["lease_token"],
                    "snapshot_id": str(snapshot),
                    "repository_state_id": str(repo),
                    "task_revision_id": str(task),
                    "task_sha256": task_hash,
                    "expected_display_url": expected,
                    "expected_title": title,
                    "expires_unix": row["expires_unix"],
                    "navigation_receipt_sha256": result.receipt.fingerprint,
                }
                HomeBrowserGrant.parse(json.dumps(doc), actor)
                temporary = self.path.with_name("." + self.path.name + "." + gid.hex + ".tmp")
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as stream:
                        json.dump(doc, stream)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(temporary, self.path)
                    if os.name == "posix":
                        fd = os.open(
                            self.path.parent,
                            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                        )
                        try:
                            os.fsync(fd)
                        finally:
                            os.close(fd)
                finally:
                    temporary.unlink(missing_ok=True)
                return {
                    "status": "granted",
                    "grant_id": str(gid),
                    "expires_unix": row["expires_unix"],
                    "navigation_receipt_sha256": result.receipt.fingerprint,
                }
            except Exception:
                if transport is not None:
                    try:
                        transport.fence_browser(transport.session)
                    except Exception:
                        pass
                raise IndeterminateExecutionError(
                    "Operator browser setup not confirmed; reconcile before retry"
                ) from None
