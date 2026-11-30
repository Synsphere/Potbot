"""Native owner consumes scoped Connect reviews and publishes fresh Syn facts."""

from __future__ import annotations

import hmac
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from potbot.controller.live_configuration import require_owner
from potbot.controller.remote_connections import latest_event, load_request, prepared, status
from potbot.controller.remote_workspaces import current_control_grant
from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.domain.remote_connections import OPERATION, proof, review
from potbot.domain.remote_use import inventory
from potbot.domain.serialization import content_hash
from potbot.persistence.database import admin_connection
from potbot.syn_release.remote_broker import NativeRouteOwner


class NativeConnector:
    def __init__(
        self, *, admin_dsn: str, schema: str, profile: Any, setup_token: str, activation: Any = None
    ) -> None:
        self.admin_dsn, self.schema, self.profile, self.setup_token = (
            admin_dsn,
            schema,
            profile,
            setup_token,
        )
        self.context = profile.context
        self.activation = activation
        self.owner = NativeRouteOwner(profile, self.grant)
        self.active_request: str | None = None
        self.next_poll = 0.0

    def transaction(self) -> Any:
        return admin_connection(self.admin_dsn, self.schema)

    def grant(self) -> Any:
        value = self.profile.value
        with self.transaction() as connection:
            require_owner(connection, self.context)
            grant = current_control_grant(
                connection, UUID(value["target_workspace_id"]), UUID(value["grant_id"])
            )
        if (
            grant.source_workspace_id != self.context.workspace_id
            or grant.principal_id != self.context.principal_id
            or str(grant.issuer_principal_id) != value["target_owner_principal_id"]
        ):
            raise ScopeDeniedError(
                "The installed remote grant belongs to another direct owner or source"
            )
        return grant

    def authenticate(self, row: dict[str, Any]) -> dict[str, Any]:
        selected = review(row["result"]["review"])
        supplied = row["result"].get("proof")
        if (
            row["principal_id"] != self.context.principal_id
            or row["idempotency_key"]
            != str(self.context.principal_id) + ":" + selected["requestId"]
            or row["result"].get("workspaceId") != str(self.context.workspace_id)
            or row["result"].get("principalId") != str(self.context.principal_id)
            or not isinstance(supplied, str)
            or len(supplied) != 64
            or any(char not in "0123456789abcdef" for char in supplied)
            or not hmac.compare_digest(supplied, proof(self.context, selected, self.setup_token))
        ):
            raise ScopeDeniedError("Native Connect review is not setup-authorized")
        return selected

    def source(self, connection: Any, row: dict[str, Any]) -> dict[str, Any]:
        accepted = self.authenticate(row)
        source = prepared(connection, self.context, accepted)
        value = self.profile.value
        deployment = connection.execute(
            "SELECT * FROM native_workspace_deployments WHERE workspace_id=%s ORDER BY revision DESC LIMIT 1",
            (UUID(value["target_workspace_id"]),),
        ).fetchone()
        if (
            accepted["prepareReceiptSha256"] != value["prepare_receipt_sha256"]
            or source["review"]["manifestSha256"] != value["manifest_sha256"]
            or source["review"]["input"]["node"]["id"] != value["node_id"]
            or source["review"]["input"]["target_workspace_id"] != value["target_workspace_id"]
            or deployment is None
            or str(deployment["node_id"]) != value["node_id"]
            or str(deployment["owner_principal_id"]) != value["target_owner_principal_id"]
            or deployment["environment_sha256"] != value["environment_sha256"]
            or deployment["root_path"] != source["review"]["input"]["project_root"]
            or deployment["execution_mode"] != "base_os"
            or deployment["execution_account"]
            != "potbot-w-" + UUID(value["target_workspace_id"]).hex[:16]
        ):
            raise ScopeDeniedError(
                "Connect differs from the native operator's installed preparation"
            )
        return accepted

    def event(
        self, request_id: str, state: str, reason: str, receipt: Any = None, observed: Any = None
    ) -> Any:
        from psycopg.types.json import Jsonb

        with self.transaction() as connection:
            require_owner(connection, self.context)
            row = load_request(connection, self.context, request_id)
            # Event scope comes from the protected original Prepare record,
            # never a node/target supplied by a native client.
            source = prepared(connection, self.context, review(row["result"]["review"]))
            selected = source["review"]["input"]
            connection.execute(
                "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s,0))",
                (
                    "native-connection:"
                    + self.schema
                    + ":"
                    + str(self.context.workspace_id)
                    + ":"
                    + request_id,
                ),
            )
            previous = latest_event(connection, self.context, request_id)
            sequence = previous["sequence"] + 1 if previous else 1
            connection.execute(
                "INSERT INTO remote_connection_events(workspace_id,request_id,sequence,principal_id,command_id,"
                "node_id,target_workspace_id,review_sha256,state,reason,receipt,receipt_sha256) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    self.context.workspace_id,
                    UUID(request_id),
                    sequence,
                    self.context.principal_id,
                    row["id"],
                    UUID(selected["node"]["id"]),
                    UUID(selected["target_workspace_id"]),
                    content_hash(row["result"]["review"]),
                    state,
                    reason,
                    Jsonb(receipt) if receipt else None,
                    content_hash(receipt) if receipt else None,
                ),
            )
            current = status(connection, self.context, row)
            if observed is not None:
                checked = inventory(observed, self.context, current)
                connection.execute(
                    "INSERT INTO remote_connection_inventory(workspace_id,request_id,principal_id,sequence,command_id,"
                    "connection_id,node_id,inventory,inventory_sha256) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        self.context.workspace_id,
                        UUID(request_id),
                        self.context.principal_id,
                        sequence,
                        row["id"],
                        UUID(checked["connectionId"]),
                        UUID(checked["nodeId"]),
                        Jsonb(checked),
                        content_hash(checked),
                    ),
                )
            return current

    def observe(self, request_id: str) -> Any:
        value = self.profile.value
        grant = self.grant()
        grant.authorize(
            self.context,
            target_workspace_id=UUID(value["target_workspace_id"]),
            permission="workspace.inspect",
            expected_revision=grant.revision,
            revocation_generation=grant.revocation_generation,
            now=datetime.now(UTC),
        )
        if self.owner.route is None:
            # Existing genuine enrollment is required. Creating new identities
            # or substituting fixture custody is never a recovery operation.
            self.owner.route = self.profile.route()
        route = self.owner.route
        receipt = route.qualify(
            context=self.context,
            node_id=UUID(value["node_id"]),
            target_workspace_id=UUID(value["target_workspace_id"]),
            prepare_receipt_sha256=value["prepare_receipt_sha256"],
            environment_sha256=value["environment_sha256"],
        )
        now = datetime.now(UTC)
        route.call("authority.update", {"grant": grant.to_dict()})
        lease = {
            "schema": "potbot.remote-control-lease/1",
            "leaseId": str(uuid4()),
            "sourceWorkspaceId": str(self.context.workspace_id),
            "sourceNodeId": value["source_node_id"],
            "targetWorkspaceId": value["target_workspace_id"],
            "targetNodeId": value["node_id"],
            "principalId": str(self.context.principal_id),
            "grantId": str(grant.id),
            "grantRevision": grant.revision,
            "grantSha256": content_hash(grant.to_dict()),
            "revocationGeneration": grant.revocation_generation,
            "permission": "workspace.inspect",
            "issuedAt": now.isoformat(),
            "expiresAt": (now + timedelta(seconds=25)).isoformat(),
        }
        actual, total, fingerprint = [], None, None
        for offset in range(0, 32, 4):
            part = route.call(
                "workspace.inventory", {"lease": lease, "offset": offset, "limit": 4}
            ).result
            if (
                set(part)
                != {
                    "schema",
                    "nodeId",
                    "workspaceId",
                    "items",
                    "total",
                    "offset",
                    "inventorySha256",
                }
                or part["schema"] != "potbot.remote-inventory/1"
                or part["nodeId"] != value["node_id"]
                or part["workspaceId"] != value["target_workspace_id"]
                or part["offset"] != offset
                or type(part["total"]) is not int
                or not 0 <= part["total"] <= 32
                or type(part["items"]) is not list
                or len(part["items"]) != min(4, max(0, part["total"] - offset))
            ):
                raise StateMismatchError(
                    "Native inventory page differs from its selected node or bound"
                )
            if total is not None and (
                part["total"] != total or part["inventorySha256"] != fingerprint
            ):
                raise StateMismatchError("Native inventory changed between bounded pages")
            total, fingerprint = part["total"], part["inventorySha256"]
            actual.extend(part["items"])
            if len(actual) == total:
                break
        expected = [
            {
                "operationId": op["native"]["operation_id"],
                "name": op["name"],
                "kind": op["kind"],
                "version": op["version"],
                "installationSha256": op["native"]["installation_sha256"],
                "environmentSha256": op["native"]["environment_sha256"],
            }
            for op in value["operations"]
        ]
        if actual != expected or fingerprint != content_hash(actual):
            raise StateMismatchError(
                "Native installed inventory differs from the Root-selected recipes"
            )
        observed = {
            "schema": "potbot.remote-use-inventory/1",
            "workspaceId": str(self.context.workspace_id),
            "principalId": str(self.context.principal_id),
            **{
                key: receipt[key]
                for key in (
                    "connectionId",
                    "nodeId",
                    "targetWorkspaceId",
                    "environmentSha256",
                    "observedAt",
                    "expiresAt",
                )
            },
            "items": [
                {
                    **item,
                    "operationRef": op["operation_ref"],
                    "profileSha256": self.profile.sha256,
                    "inputType": op["input_type_ref"],
                    "outputType": op["output_type_ref"],
                    "qualification": "installed",
                }
                for item, op in zip(actual, value["operations"], strict=True)
            ],
        }
        return self.event(request_id, "connected", "native_route_qualified", receipt, observed)

    def process(self, request_id: str) -> Any:
        with self.transaction() as connection:
            require_owner(connection, self.context)
            row = load_request(connection, self.context, request_id)
            previous = latest_event(connection, self.context, request_id)
            try:
                accepted = self.source(connection, row)
            except ScopeDeniedError:
                accepted = None
        if accepted is None:
            return self.event(request_id, "blocked", "native_setup_or_preparation_mismatch")
        if previous and previous["state"] in {
            "disconnected",
            "revoked",
            "blocked",
            "needs_reconciliation",
        }:
            return None
        if accepted["action"] == "disconnect":
            self.owner.route = None
            self.active_request = None
            return self.event(request_id, "disconnected", "native_route_detached_leases_expire")
        if self.active_request is not None and self.active_request != request_id:
            self.event(
                self.active_request, "disconnected", "superseded_by_explicit_connection_request"
            )
        self.active_request = request_id
        if previous is None:
            self.event(request_id, "accepted", "native_operator_accepted_review")
        try:
            grant = self.grant()
            if grant.revoked or grant.expires_at <= datetime.now(UTC):
                if self.owner.route is not None:
                    try:
                        self.owner.route.call("authority.update", {"grant": grant.to_dict()})
                    finally:
                        self.owner.route = None
                return self.event(
                    request_id,
                    "revoked" if grant.revoked else "degraded",
                    "native_control_revoked" if grant.revoked else "native_control_expired",
                )
            if self.profile.value.get("target_services_sha256") is not None:
                if previous and previous["state"] == "awaiting_unlock":
                    return None
                if previous is None or previous["state"] == "accepted":
                    if self.activation is None:
                        return self.event(
                            request_id, "blocked", "native_service_activation_adapter_required"
                        )
                    with self.transaction() as connection:
                        source = prepared(connection, self.context, accepted)
                    self.event(request_id, "activating", "native_service_start_intent_retained")
                    try:
                        started = self.activation.start(self.profile, source)
                    except Exception:
                        return self.event(
                            request_id,
                            "needs_reconciliation",
                            "native_service_activation_unconfirmed",
                        )
                    if started == "enrollment_required":
                        return self.event(
                            request_id, "awaiting_unlock", "native_private_enrollment_required"
                        )
                    self.event(request_id, "connecting", "native_installed_services_started")
            return self.observe(request_id)
        except Exception:
            self.owner.route = None
            # Public state names the real requirement; no host/key/DB exception
            # text enters the API. A retained identity is never auto-replaced.
            return self.event(request_id, "degraded", "native_enrollment_unlock_or_route_required")

    def tick(self) -> None:
        if time.monotonic() < self.next_poll:
            return
        self.next_poll = time.monotonic() + 5
        value = self.profile.value
        with self.transaction() as connection:
            require_owner(connection, self.context)
            rows = connection.execute(
                "SELECT c.* FROM command_results c WHERE c.workspace_id=%s AND c.principal_id=%s "
                "AND c.operation=%s AND EXISTS(SELECT 1 FROM remote_provisioning_events p WHERE p.workspace_id=c.workspace_id "
                "AND p.request_id::text=c.result->'review'->>'prepareRequestId' AND p.receipt_sha256=%s) "
                "ORDER BY c.recorded_at DESC,c.id DESC LIMIT 1",
                (
                    self.context.workspace_id,
                    self.context.principal_id,
                    OPERATION,
                    value["prepare_receipt_sha256"],
                ),
            ).fetchall()
        if rows:
            self.process(rows[0]["result"]["review"]["requestId"])


def main(argv: Any = None) -> int:
    import argparse
    import os
    import signal
    import threading
    from pathlib import Path

    from potbot.tools.native_remote_profile import NativeRemoteProfile

    parser = argparse.ArgumentParser(prog="potbot remote-workspace process-connections")
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--schema", default="potbot")
    parser.add_argument("--credential-profile")
    parser.add_argument("--confirm", required=True, action="store_true")
    args = parser.parse_args(argv)
    try:
        if os.name != "posix" or os.getuid() != 0:
            raise ScopeDeniedError("Native connections require the installed Root controller")
        from potbot.credentials import CredentialStore, credential_profile, resolve_postgres_dsn

        profile = NativeRemoteProfile.read(args.profile)
        store = CredentialStore(args.credential_profile or credential_profile())
        token = store.get("api.setup_token")
        if not token:
            raise ScopeDeniedError("Native Connect setup capability is locked or unavailable")
        from potbot.dependencies import project_root
        from potbot.tools.remote_service_activation import RemoteServiceActivation
        from potbot.tools.remote_ssh import OpenSSH

        activation = RemoteServiceActivation(
            OpenSSH(store, project_root() / ".potbot/remote-provisioning/ssh")
        )
        operator = NativeConnector(
            admin_dsn=resolve_postgres_dsn("admin", store=store, interactive=False),
            schema=args.schema,
            profile=profile,
            setup_token=token,
            activation=activation,
        )
        stopped = threading.Event()
        for signum in (signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, lambda *_: stopped.set())
        operator.owner.serve(stopped, operator.tick)
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception:
        print('{"error":"native_connections_unavailable_no_identity_replacement"}', flush=True)
        return 1
