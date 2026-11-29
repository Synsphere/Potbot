"""Minimal target controller: native Syn RPC, direct grants and an effect spool.

No database DSN, hosted provider credential or Root key is accepted by this
service. Home remains authoritative for tasks, budgets and current control.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.domain.live_controls import digest, identity
from potbot.domain.remote_execution import TargetAuthority, effect_sha256, envelope
from potbot.domain.remote_workspaces import CONTROL_PERMISSIONS, WorkspaceControlGrant
from potbot.domain.serialization import canonical_json, content_hash
from potbot.syn_release.native_client import native_client
from potbot.tools.native_workspace_executor import (
    SystemdNativeExecutor,
    checked_executable,
)
from potbot.tools.remote_effect_journal import EffectJournal


def parse_grant(value: Any) -> WorkspaceControlGrant:
    if (
        type(value) is not dict
        or set(value)
        != {
            "schema",
            "id",
            "workspace_id",
            "issuer_principal_id",
            "source_workspace_id",
            "principal_id",
            "permissions",
            "expires_at",
            "revision",
            "revocation_generation",
            "revoked",
            "delegation",
        }
        or value["schema"] != "workspace.control-grant/1"
        or value["delegation"] is not False
    ):
        raise ScopeDeniedError("Remote control requires its exact direct owner-issued grant")
    for key in ("id", "workspace_id", "issuer_principal_id", "source_workspace_id", "principal_id"):
        identity(value[key])
    grant = WorkspaceControlGrant(
        id=UUID(value["id"]),
        workspace_id=UUID(value["workspace_id"]),
        issuer_principal_id=UUID(value["issuer_principal_id"]),
        source_workspace_id=UUID(value["source_workspace_id"]),
        principal_id=UUID(value["principal_id"]),
        permissions=tuple(value["permissions"]),
        expires_at=datetime.fromisoformat(value["expires_at"]),
        revision=value["revision"],
        revocation_generation=value["revocation_generation"],
        revoked=value["revoked"],
    )
    if grant.to_dict() != value:
        raise ScopeDeniedError("Remote grant uses changed or noncanonical fields")
    return grant


class GrantReplica:
    """Durable target cache updated only by its pinned Home authority over Syn."""

    def __init__(
        self, journal: EffectJournal, authority: TargetAuthority, owner_principal_id: UUID
    ) -> None:
        self.journal, self.authority, self.owner = journal, authority, owner_principal_id
        with journal.transaction() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS grants(id TEXT PRIMARY KEY, revision INTEGER NOT NULL, "
                "generation INTEGER NOT NULL, sha256 TEXT NOT NULL, value TEXT NOT NULL)"
            )

    def update(self, sender: str, value: Any) -> WorkspaceControlGrant:
        grant = parse_grant(value)
        if (
            sender != self.authority.source_syn_sha256
            or grant.workspace_id != self.authority.workspace_id
            or grant.source_workspace_id != self.authority.source_workspace_id
            or grant.issuer_principal_id != self.owner
        ):
            raise ScopeDeniedError("Grant update is outside the pinned native Home authority")
        sha = content_hash(grant.to_dict())
        with self.journal.transaction() as connection:
            found = connection.execute(
                "SELECT * FROM grants WHERE id=?", (str(grant.id),)
            ).fetchone()
            if found:
                previous = parse_grant(json.loads(found["value"]))
                if previous.revision == grant.revision and found["sha256"] == sha:
                    return grant
                if (
                    previous.revoked
                    or grant.revision <= previous.revision
                    or grant.revocation_generation <= previous.revocation_generation
                    or previous.principal_id != grant.principal_id
                ):
                    raise ScopeDeniedError(
                        "Revoked, stale or substituted grant cannot replace target authority"
                    )
            connection.execute(
                "INSERT INTO grants VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision, "
                "generation=excluded.generation,sha256=excluded.sha256,value=excluded.value",
                (
                    str(grant.id),
                    grant.revision,
                    grant.revocation_generation,
                    sha,
                    canonical_json(grant.to_dict()),
                ),
            )
        return grant

    def current(self, grant_id: str) -> WorkspaceControlGrant:
        identity(grant_id)
        with self.journal.transaction() as connection:
            row = connection.execute("SELECT value FROM grants WHERE id=?", (grant_id,)).fetchone()
        if row is None:
            raise ScopeDeniedError("No current target authority has been received from Home")
        return parse_grant(json.loads(row["value"]))


def control_lease(
    value: Any,
    authority: TargetAuthority,
    sender: str,
    grant: WorkspaceControlGrant,
    *,
    permission: str,
    now: datetime | None = None,
) -> None:
    fields = {
        "schema",
        "leaseId",
        "sourceWorkspaceId",
        "sourceNodeId",
        "targetWorkspaceId",
        "targetNodeId",
        "principalId",
        "grantId",
        "grantRevision",
        "grantSha256",
        "revocationGeneration",
        "permission",
        "issuedAt",
        "expiresAt",
    }
    if type(value) is not dict or set(value) != fields:
        raise ScopeDeniedError("An exact fresh control lease is required")
    for name in (
        "leaseId",
        "sourceWorkspaceId",
        "sourceNodeId",
        "targetWorkspaceId",
        "targetNodeId",
        "principalId",
        "grantId",
    ):
        identity(value[name])
    digest(value["grantSha256"])
    at, expires = (datetime.fromisoformat(value[name]) for name in ("issuedAt", "expiresAt"))
    current = now or datetime.now(UTC)
    if (
        value["schema"] != "potbot.remote-control-lease/1"
        or sender != authority.source_syn_sha256
        or value["sourceWorkspaceId"] != str(authority.source_workspace_id)
        or value["sourceNodeId"] != str(authority.source_node_id)
        or value["targetWorkspaceId"] != str(authority.workspace_id)
        or value["targetNodeId"] != str(authority.node_id)
        or value["grantId"] != str(grant.id)
        or value["grantSha256"] != content_hash(grant.to_dict())
        or value["permission"] != permission
        or permission not in CONTROL_PERMISSIONS
        or at.utcoffset() is None
        or expires.utcoffset() is None
        or not 0 < (expires - at).total_seconds() <= 30
        or not at <= current < expires
    ):
        raise ScopeDeniedError("Control lease differs from its direct source, grant or deadline")
    grant.authorize(
        WorkspaceContext(authority.source_workspace_id, UUID(value["principalId"])),
        target_workspace_id=authority.workspace_id,
        permission=permission,
        expected_revision=value["grantRevision"],
        revocation_generation=value["revocationGeneration"],
        now=current,
    )


class NativeWorkspaceRunner:
    def __init__(
        self,
        *,
        route: Any,
        authority: TargetAuthority,
        grants: GrantReplica,
        executor: SystemdNativeExecutor,
        environment_sha256: str,
        inventory: list[dict[str, Any]],
    ) -> None:
        if route.remote.node_sha256 != authority.source_syn_sha256 or route.local.policy[
            "workspace_id"
        ] != str(authority.workspace_id):
            raise ScopeDeniedError("Target runner and native route have different direct authority")
        self.route, self.authority, self.grants, self.executor = route, authority, grants, executor
        self.environment_sha256, self.inventory = digest(environment_sha256), inventory
        self.fenced = False

    def _effect(self, value: Any, sender: str) -> dict[str, Any]:
        selected = envelope(value)
        return self.authority.authorize(selected, sender, self.grants.current(selected["grantId"]))

    def handle(
        self, method: str, params: dict[str, Any], native_receipt: dict[str, Any]
    ) -> dict[str, Any]:
        sender = native_receipt["envelope"]["header"]["node"]
        if self.fenced or sender != self.authority.source_syn_sha256:
            raise ScopeDeniedError(
                "Remote controller is fenced or the sender is outside its direct registration"
            )
        if method == "host.qualify":
            native_host_status = native_client("native_host").native_host_status

            if (
                set(params) != {"challenge", "workspaceId", "nodeId", "environmentSha256"}
                or params["workspaceId"] != str(self.authority.workspace_id)
                or params["nodeId"] != str(self.authority.node_id)
                or params["environmentSha256"] != self.environment_sha256
            ):
                raise ScopeDeniedError("Fresh host qualification belongs to another deployment")
            digest(params["challenge"])
            ready = {"tools": False, "models": False, "gui": False}
            for item in self.inventory:
                operation = self.executor.operations[item["operationId"]]
                checked_executable(operation)
                # This proves a callable installed recipe; a successful model
                # result and GUI stream have their own qualification receipts.
                if operation.permission == "tool.execute":
                    ready["tools"] = True
            return {
                "nativeStatus": native_host_status(
                    challenge=params["challenge"], **self.route.local.options()
                ),
                "environmentSha256": self.environment_sha256,
                "capabilities": ready,
            }
        if method == "authority.update":
            if set(params) != {"grant"}:
                raise ScopeDeniedError("Grant replication has an invalid envelope")
            grant = self.grants.update(sender, params["grant"])
            self.tick()
            return {"grantSha256": content_hash(grant.to_dict()), "revision": grant.revision}
        if method == "workspace.inventory":
            if set(params) != {"lease", "offset", "limit"}:
                raise ScopeDeniedError("Inventory requires an exact fresh inspection lease")
            selected = params["lease"]
            offset, limit = params["offset"], params["limit"]
            if (
                type(offset) is not int
                or type(limit) is not int
                or not 0 <= offset <= 32
                or not 1 <= limit <= 4
            ):
                raise ScopeDeniedError("Native inventory requires a bounded page")
            control_lease(
                selected,
                self.authority,
                sender,
                self.grants.current(selected["grantId"]),
                permission="workspace.inspect",
            )
            items = []
            for item in self.inventory:
                checked_executable(self.executor.operations[item["operationId"]])
                items.append(
                    {
                        key: item[key]
                        for key in (
                            "operationId",
                            "name",
                            "kind",
                            "version",
                            "installationSha256",
                            "environmentSha256",
                        )
                    }
                )
            return {
                "schema": "potbot.remote-inventory/1",
                "nodeId": str(self.authority.node_id),
                "workspaceId": str(self.authority.workspace_id),
                "items": items[offset : offset + limit],
                "offset": offset,
                "total": len(items),
                "inventorySha256": content_hash(items),
            }
        if method in {
            "effect.admit",
            "effect.status",
            "effect.renew",
            "effect.cancel",
            "effect.output",
        }:
            if set(params) != (
                {"effect", "offset", "length"} if method == "effect.output" else {"effect"}
            ):
                raise ScopeDeniedError("Remote effect method has an invalid envelope")
            selected = self._effect(params["effect"], sender)
            effect_id = selected["effectId"]
            if method == "effect.admit":
                return self.executor.admit(selected)
            retained = self.executor.journal.read(effect_id)
            if retained["effectSha256"] != effect_sha256(selected):
                raise ScopeDeniedError("Remote effect query changed its original task or work")
            if method == "effect.renew":
                return self.executor.journal.renew(selected, boot_id=self.executor.boot_id)
            if method == "effect.status":
                return self.executor.reconcile(effect_id)
            if method == "effect.cancel":
                return self.executor.cancel(effect_id, reason="home_requested_cancellation")
            offset, length = params["offset"], params["length"]
            if (
                type(offset) is not int
                or type(length) is not int
                or not 0 <= offset <= 65536
                or not 1 <= length <= 2048
            ):
                raise ScopeDeniedError("Remote output range exceeds its bound")
            finished = self.executor.reconcile(effect_id)
            if finished["state"] not in {"succeeded", "failed"} or not finished["outcome"]:
                raise StateMismatchError("Remote output has no reconciled terminal receipt")
            path = self.executor.journal.directory / UUID(effect_id).hex / "output.json"
            # Reconciliation checked the closed file, owner, size and digest.
            raw = path.read_bytes()
            import hashlib

            if hashlib.sha256(raw).hexdigest() != finished["outcome"]["outputSha256"]:
                raise StateMismatchError("Remote output changed after completion")
            return {
                "effectId": effect_id,
                "sha256": finished["outcome"]["outputSha256"],
                "bytes": len(raw),
                "offset": offset,
                "data": base64.b64encode(raw[offset : offset + length]).decode("ascii"),
            }
        raise ScopeDeniedError("Remote method is not installed")

    def tick(self) -> None:
        def valid(effect_id: str) -> bool:
            try:
                selected = self.executor.journal.binding(effect_id)
                grant = self.grants.current(selected["grantId"])
                # Existing lease validity is checked by executor.tick. This
                # check independently applies the latest replicated revocation.
                grant.authorize(
                    WorkspaceContext(
                        self.authority.source_workspace_id, UUID(selected["principalId"])
                    ),
                    target_workspace_id=self.authority.workspace_id,
                    permission=selected["permission"],
                    expected_revision=selected["grantRevision"],
                    revocation_generation=selected["revocationGeneration"],
                    now=datetime.now(UTC),
                )
                return not self.fenced
            except Exception:
                return False

        self.executor.tick(authority_valid=valid)

    def run(self, stopped: Any) -> None:
        try:
            while not stopped.is_set():
                self.route.carrier.exchange("status")
                self.route.observe()
                self.route.endpoint.serve_once(self.handle)
                self.tick()
                stopped.wait(0.1)
        finally:
            self.fenced = True
            self.executor.tick(authority_valid=lambda _effect_id: False)


def main(argv: Any = None) -> int:
    import argparse
    import os
    import signal
    import threading
    from pathlib import Path

    from potbot.syn_release.contracts import document, fields
    from potbot.syn_release.remote_route import NativeRemoteRoute
    from potbot.tools.native_remote_profile import host_pins, protected_bytes
    from potbot.tools.native_workspace_executor import NativeOperation

    parser = argparse.ArgumentParser(prog="potbot remote-workspace run-native")
    parser.add_argument("--profile", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if os.name != "posix" or os.getuid() != 0:
            raise ScopeDeniedError("Native runner requires the installed Linux Root controller")
        selected = fields(
            document(protected_bytes(args.profile)),
            {
                "profile",
                "workspace_id",
                "node_id",
                "source_workspace_id",
                "source_node_id",
                "owner_principal_id",
                "environment_sha256",
                "route",
                "executor",
                "inventory",
            },
        )
        if selected["profile"] != "potbot.native-remote-target/1":
            raise ScopeDeniedError("Unknown target-native runner profile")
        for name in (
            "workspace_id",
            "node_id",
            "source_workspace_id",
            "source_node_id",
            "owner_principal_id",
        ):
            identity(selected[name])
        digest(selected["environment_sha256"])
        pins = fields(
            selected["route"],
            {
                "local",
                "remote",
                "scope",
                "relay_socket",
                "relay_peer_id",
                "remote_peer_id",
                "relay_configuration_sha256",
            },
        )
        local, remote = host_pins(pins["local"]), host_pins(pins["remote"])
        if (
            local.policy["workspace_id"] != selected["workspace_id"]
            or local.policy["node_id"] != selected["node_id"]
            or remote.policy["workspace_id"] != selected["source_workspace_id"]
            or remote.policy["node_id"] != selected["source_node_id"]
        ):
            raise ScopeDeniedError("Target profile changed the independently enrolled native nodes")
        resources = fields(
            selected["executor"],
            {
                "spool",
                "project_root",
                "account",
                "uid",
                "gid",
                "operations",
                "memory_capacity_bytes",
                "max_concurrent",
            },
        )
        if type(resources["operations"]) is not list or len(resources["operations"]) > 32:
            raise ScopeDeniedError("Native target has too many installed operations")
        operations = tuple(
            NativeOperation(
                **{
                    **fields(raw, set(NativeOperation.__dataclass_fields__)),
                    "argv": tuple(raw["argv"]),
                }
            )
            for raw in resources["operations"]
        )
        metadata = selected["inventory"]
        if type(metadata) is not list or len(metadata) != len(operations):
            raise ScopeDeniedError("Native inventory differs from installed target recipes")
        for item, operation in zip(metadata, operations, strict=True):
            fields(
                item,
                {
                    "operationId",
                    "name",
                    "kind",
                    "version",
                    "installationSha256",
                    "environmentSha256",
                },
            )
            if (
                item["operationId"] != operation.operation_id
                or item["installationSha256"] != operation.installation_sha256
                or item["environmentSha256"] != selected["environment_sha256"]
                or operation.environment_sha256 != selected["environment_sha256"]
                or {"tool.execute": "tool", "model.invoke": "model", "apps.launch": "application"}[
                    operation.permission
                ]
                != item["kind"]
            ):
                raise ScopeDeniedError("Native inventory substituted an operation or environment")
            for name in ("name", "version"):
                if (
                    not isinstance(item[name], str)
                    or not 1 <= len(item[name]) <= 240
                    or any(ord(char) < 32 for char in item[name])
                ):
                    raise ScopeDeniedError("Native inventory public metadata is invalid")
        journal = EffectJournal(Path(resources["spool"]))
        executor = SystemdNativeExecutor(
            journal,
            workspace_id=UUID(selected["workspace_id"]),
            project_root=Path(resources["project_root"]),
            account=resources["account"],
            uid=resources["uid"],
            gid=resources["gid"],
            operations=operations,
            memory_capacity_bytes=resources["memory_capacity_bytes"],
            max_concurrent=resources["max_concurrent"],
        )
        authority = TargetAuthority(
            UUID(selected["workspace_id"]),
            UUID(selected["node_id"]),
            UUID(selected["source_workspace_id"]),
            UUID(selected["source_node_id"]),
            remote.node_sha256,
        )
        grants = GrantReplica(journal, authority, UUID(selected["owner_principal_id"]))
        route = NativeRemoteRoute(
            local=local,
            remote=remote,
            scope=pins["scope"],
            relay_socket=Path(pins["relay_socket"]),
            relay_peer_id=pins["relay_peer_id"],
            remote_peer_id=pins["remote_peer_id"],
            relay_configuration_sha256=pins["relay_configuration_sha256"],
        )
        runner = NativeWorkspaceRunner(
            route=route,
            authority=authority,
            grants=grants,
            executor=executor,
            environment_sha256=selected["environment_sha256"],
            inventory=metadata,
        )
        stopped = threading.Event()
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, lambda *_: stopped.set())
        runner.run(stopped)
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception:
        print('{"error":"native_remote_runner_unavailable_no_relaunch"}', flush=True)
        return 1
