"""Native credential/administrator owner for durable SSH and bootstrap work."""

from __future__ import annotations

import hmac
import json
import secrets
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from potbot.controller.live_configuration import require_owner
from potbot.controller.remote_provisioning import (
    checked_inspection,
    latest_event,
    load_request,
    progress,
    source_prepare,
)
from potbot.controller.remote_workspaces import record_provisioning_plan, register_node
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.remote_provisioning import OPERATION, TERMINAL, proof, registration, review
from potbot.domain.serialization import canonical_json, content_hash
from potbot.persistence.database import admin_connection
from potbot.tools.remote_planning import plan_from_value
from potbot.tools.remote_preflight import ReleasePin
from potbot.tools.remote_release_material import NativeReleaseCache
from potbot.tools.remote_ssh import OpenSSH, RemoteFailure


@dataclass
class NativeProvisioner:
    admin_dsn: str
    schema: str
    context: WorkspaceContext
    setup_token: str
    ssh: OpenSSH
    releases: NativeReleaseCache
    project_prefix: str = "/srv/potbot/workspaces"

    def transaction(self) -> Any:
        return admin_connection(self.admin_dsn, self.schema)

    @contextmanager
    def lease(self, request_id: str) -> Any:
        import psycopg

        # The session lock survives short receipt transactions, without holding
        # a database transaction open across a bounded remote installation.
        with psycopg.connect(self.admin_dsn, autocommit=True) as connection:
            key = (
                "remote-prepare:"
                + self.schema
                + ":"
                + str(self.context.workspace_id)
                + ":"
                + request_id
            )
            result = connection.execute(
                "SELECT pg_catalog.pg_try_advisory_lock(pg_catalog.hashtextextended(%s,0))", (key,)
            ).fetchone()
            if not result or not result[0]:
                raise RemoteFailure("native_preparation_in_progress")
            try:
                yield
            finally:
                connection.execute(
                    "SELECT pg_catalog.pg_advisory_unlock(pg_catalog.hashtextextended(%s,0))",
                    (key,),
                )

    def event(
        self, request_id: str, state: str, reason: str, receipt: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        from psycopg.types.json import Jsonb

        with self.transaction() as connection:
            require_owner(connection, self.context)
            row = load_request(connection, self.context, request_id)
            previous = latest_event(connection, self.context, request_id)
            sequence = previous["sequence"] + 1 if previous else 1
            connection.execute(
                "INSERT INTO remote_provisioning_events(workspace_id,request_id,sequence,principal_id,command_id,review_sha256,state,reason,receipt,receipt_sha256) "
                "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    self.context.workspace_id,
                    UUID(request_id),
                    sequence,
                    self.context.principal_id,
                    row["id"],
                    content_hash(row["result"]["review"]),
                    state,
                    reason,
                    Jsonb(receipt) if receipt else None,
                    content_hash(receipt) if receipt else None,
                ),
            )
            return progress(connection, self.context, row)

    def authenticate(self, row: dict[str, Any]) -> dict[str, Any]:
        accepted = review(row["result"]["review"], self.context)
        if (
            row["principal_id"] != self.context.principal_id
            or row["idempotency_key"]
            != str(self.context.principal_id) + ":" + accepted["requestId"]
            or row["result"].get("workspaceId") != str(self.context.workspace_id)
            or row["result"].get("principalId") != str(self.context.principal_id)
            or not hmac.compare_digest(
                str(row["result"].get("proof", "")), proof(self.context, accepted, self.setup_token)
            )
        ):
            raise ScopeDeniedError("The native preparation review is not authenticated")
        return accepted

    def _prepare(
        self, accepted: dict[str, Any], *, source: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        original = source or accepted
        node = registration(original["input"]["node"])
        plan = plan_from_value(original["input"])
        reconcile = accepted["action"] == "reconcile"
        resume = accepted["action"] == "resume"
        with self.transaction() as connection:
            require_owner(connection, self.context)
            if not source:
                checked_inspection(connection, self.context, original, datetime.now(UTC))
            register_node(connection, node)
            attempt = record_provisioning_plan(
                connection,
                node,
                plan,
                reviewed_manifest_sha256=original["manifestSha256"],
                idempotency_key=original["requestId"],
            )
        # Reconnect with the same host pin before every prepare/status command.
        observed = self.ssh.inspect(node, original["input"]["project_root"])
        observation = observed["observation"]
        if observation["boot_id"] != original["input"]["observation"]["boot_id"]:
            raise RemoteFailure("native_host_boot_changed")
        candidate = {**original["input"], "observation": observation}
        current = plan_from_value(candidate)["manifest"]
        if not current["host_facts_compatible"]:
            raise RemoteFailure("native_host_no_longer_compatible")
        if any(
            observation[key] != original["input"]["observation"][key]
            for key in ("system", "os_id", "os_version", "architecture", "python_version")
        ):
            raise RemoteFailure("native_host_facts_changed")
        material = (
            []
            if reconcile or resume
            else [
                self.releases.verified(ReleasePin(**item)) for item in original["input"]["releases"]
            ]
        )
        nonce = secrets.token_hex(32)
        packet = {
            "schema": "potbot.native-prepare-command/1",
            "nonce": nonce,
            "operation": "status" if reconcile else "resume" if resume else "prepare",
            "attemptId": str(attempt),
            "manifest": plan["manifest"],
            "manifestSha256": original["manifestSha256"],
            "expectedBootId": observation["boot_id"],
            "projectPrefix": self.project_prefix,
            "checkpointSha256": accepted.get("checkpointSha256"),
            "releases": material,
        }
        self.event(
            accepted["requestId"],
            "preparing",
            "checking_original_native_attempt"
            if reconcile
            else "verified_material_before_native_apply",
        )
        try:
            if resume:
                status_packet = {**packet, "operation": "status", "releases": []}
                status = self.ssh.prepare(
                    node, canonical_json(status_packet).encode(), mutate=False
                )
                retained = status.get("receipt", {})
                if (
                    set(status) != {"ok", "nonce", "receipt"}
                    or status["ok"] is not True
                    or status["nonce"] != nonce
                    or retained.get("attemptId") != str(attempt)
                    or retained.get("manifestSha256") != original["manifestSha256"]
                    or retained.get("bootId") != observation["boot_id"]
                    or retained.get("checkpointSha256") != accepted["checkpointSha256"]
                ):
                    raise RemoteFailure("native_checkpoint_changed")
                if retained.get("phase") == "prepared":
                    raise RemoteFailure("native_attempt_already_prepared")
                packet["operation"] = (
                    "prepare" if retained.get("phase") == "not_started" else "resume"
                )
                packet["releases"] = [
                    self.releases.verified(ReleasePin(**item))
                    for item in original["input"]["releases"]
                ]
            result = self.ssh.prepare(node, canonical_json(packet).encode(), mutate=not reconcile)
            if (
                result.get("nonce") != nonce
                or result.get("ok") is not True
                or set(result) != {"ok", "nonce", "receipt"}
            ):
                raise RemoteFailure("native_preparation_unconfirmed", uncertain=not reconcile)
            receipt = result["receipt"]
            if (
                receipt.get("attemptId") != str(attempt)
                or receipt.get("manifestSha256") != original["manifestSha256"]
                or receipt.get("bootId") != observation["boot_id"]
            ):
                raise RemoteFailure("native_prepare_reply_invalid", uncertain=not reconcile)
            if receipt.get("phase") == "prepared":
                expected = sorted(original["input"]["releases"], key=lambda item: item["component"])
                actual = sorted(
                    [{key: item[key] for key in expected[0]} for item in receipt["packages"]],
                    key=lambda item: item["component"],
                )
                if actual != expected:
                    raise RemoteFailure("native_prepare_reply_invalid", uncertain=not reconcile)
                return self.event(
                    accepted["requestId"],
                    "prepared",
                    "bootstrap_prepared_enrollment_required",
                    receipt,
                )
            return self.event(
                accepted["requestId"],
                "needs_reconciliation",
                "native_checkpoint_requires_explicit_resume",
                receipt,
            )
        except RemoteFailure:
            raise
        except Exception:
            raise RemoteFailure("native_preparation_unconfirmed", uncertain=not reconcile) from None

    def process(self, request_id: str) -> dict[str, Any]:
        with self.lease(request_id):
            with self.transaction() as connection:
                require_owner(connection, self.context)
                row = load_request(connection, self.context, request_id)
                prior = latest_event(connection, self.context, request_id)
                if prior and prior["state"] in TERMINAL:
                    return progress(connection, self.context, row)
            try:
                accepted = self.authenticate(row)
            except ScopeDeniedError:
                return self.event(request_id, "blocked", "native_setup_proof_invalid")
            if prior:
                return self.event(request_id, "needs_reconciliation", "native_attempt_interrupted")
            self.event(request_id, "accepted", "native_operator_accepted_review")
            try:
                if accepted["action"] == "inspect":
                    node = registration(accepted["input"]["node"])
                    receipt = self.ssh.inspect(node, accepted["input"]["project_root"])
                    with self.transaction() as connection:
                        require_owner(connection, self.context)
                        register_node(connection, node)
                    return self.event(
                        request_id, "inspected", "ssh_identity_authenticated", receipt
                    )
                if accepted["action"] in {"reconcile", "resume"}:
                    with self.transaction() as connection:
                        source = self.authenticate(
                            source_prepare(connection, self.context, accepted)
                        )
                    with self.lease(source["requestId"]):
                        return self._prepare(accepted, source=source)
                return self._prepare(accepted)
            except RemoteFailure as error:
                state = (
                    "needs_reconciliation"
                    if error.uncertain and accepted["action"] != "inspect"
                    else "awaiting_unlock"
                    if error.reason
                    in {"native_credential_store_locked", "ssh_authentication_failed"}
                    else "blocked"
                )
                return self.event(request_id, state, error.reason)
            except Exception:
                return self.event(
                    request_id,
                    "needs_reconciliation" if accepted["action"] != "inspect" else "blocked",
                    "native_operation_unconfirmed",
                )

    def pending(self) -> list[str]:
        with self.transaction() as connection:
            require_owner(connection, self.context)
            rows = connection.execute(
                "SELECT c.result FROM command_results c WHERE c.workspace_id=%s AND c.principal_id=%s "
                "AND c.operation=%s AND COALESCE((SELECT e.state FROM remote_provisioning_events e "
                "WHERE e.workspace_id=c.workspace_id AND e.request_id::text=c.result->'review'->>'requestId' "
                "ORDER BY e.sequence DESC LIMIT 1),'requested') IN ('requested','accepted','preparing') "
                "ORDER BY c.recorded_at,c.id LIMIT 20",
                (self.context.workspace_id, self.context.principal_id, OPERATION),
            ).fetchall()
        return [review(row["result"]["review"], self.context)["requestId"] for row in rows]


def main(argv: Any = None) -> int:
    import argparse
    import time

    from potbot.credentials import CredentialStore, credential_profile, resolve_postgres_dsn
    from potbot.dependencies import project_root
    from potbot.domain.errors import DomainError

    parser = argparse.ArgumentParser(prog="potbot remote-workspace process-provisioning")
    parser.add_argument("--workspace-id", type=UUID, required=True)
    parser.add_argument("--owner-principal-id", type=UUID, required=True)
    parser.add_argument("--request-id", type=UUID)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--schema", default="potbot")
    parser.add_argument("--credential-profile")
    parser.add_argument("--release-root", type=Path)
    parser.add_argument("--project-prefix", default="/srv/potbot/workspaces")
    parser.add_argument("--confirm", action="store_true", required=True)
    args = parser.parse_args(argv)
    try:
        store = CredentialStore(args.credential_profile or credential_profile())
        token = store.get("api.setup_token")
        if not token:
            raise InvalidInputError("The native setup capability is required")
        directory = project_root() / ".potbot/remote-provisioning"
        operator = NativeProvisioner(
            resolve_postgres_dsn("admin", store=store, interactive=False),
            args.schema,
            WorkspaceContext(args.workspace_id, args.owner_principal_id),
            token,
            OpenSSH(store, directory / "ssh"),
            NativeReleaseCache(args.release_root or directory / "releases"),
            args.project_prefix,
        )
        while True:
            for identity in [str(args.request_id)] if args.request_id else operator.pending():
                try:
                    result = operator.process(identity)
                except RemoteFailure as error:
                    if args.watch and error.reason == "native_preparation_in_progress":
                        continue
                    raise
                print(json.dumps({"result": result}, sort_keys=True), flush=True)
            if not args.watch or args.request_id:
                return 0
            time.sleep(1)
    except KeyboardInterrupt:
        return 0
    except (DomainError, RemoteFailure):
        print(json.dumps({"error": "native_provisioning_unavailable"}), flush=True)
        return 1
    except Exception:
        print(json.dumps({"error": "native_provisioning_unconfirmed"}), flush=True)
        return 1
