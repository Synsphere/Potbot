"""Real native Syn request/reply route; SSH is never a work-dispatch fallback."""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.domain.remote_connections import receipt
from potbot.domain.serialization import content_hash
from potbot.syn_release.native_client import native_client


@dataclass(frozen=True)
class NativeHostPins:
    socket_path: Path
    owner_uid: int
    policy: dict[str, Any]
    node_sha256: str
    operator_sha256: str
    version: str
    configuration_sha256: str
    assignment_sha256: str
    group_id: str
    group_epoch: int

    def options(self) -> dict[str, Any]:
        return {
            "socket_path": self.socket_path,
            "owner_uid": self.owner_uid,
            "expected_policy": self.policy,
            "expected_hash": self.node_sha256,
            "expected_operator": self.operator_sha256,
            "expected_version": self.version,
            "configuration_sha256": self.configuration_sha256,
            "assignment_sha256": self.assignment_sha256,
            "expected_group": self.group_id,
            "expected_epoch": self.group_epoch,
        }


class NativeRemoteRoute:
    """One root controller owns a two-member native Syn receive queue."""

    def __init__(
        self,
        *,
        local: NativeHostPins,
        remote: NativeHostPins,
        scope: dict[str, Any],
        relay_socket: Path,
        relay_peer_id: str,
        remote_peer_id: str,
        relay_configuration_sha256: str,
    ) -> None:
        native_host_status = native_client("native_host").native_host_status
        checked_scope = native_client("pubsub").scope
        Endpoint, NativeCarrier = (
            native_client("remote_rpc").Endpoint,
            native_client("remote_rpc").NativeCarrier,
        )
        self.local, self.remote = local, remote
        self.scope = checked_scope(scope)
        if (
            local.operator_sha256 != remote.operator_sha256
            or scope["operator"] != local.operator_sha256
            or {item["body"]["node_public_key_hash"] for item in self.scope["members"]}
            != {local.node_sha256, remote.node_sha256}
            or local.node_sha256 == remote.node_sha256
            or local.group_id != remote.group_id
            or local.group_epoch != remote.group_epoch
        ):
            raise ScopeDeniedError(
                "Remote route requires two independently pinned native controllers under the existing operator"
            )
        self.relay_socket, self.relay_peer_id, self.remote_peer_id = (
            relay_socket,
            relay_peer_id,
            remote_peer_id,
        )
        self.relay_configuration_sha256 = relay_configuration_sha256
        local_status = native_host_status(**local.options())["status"]
        observed = self.observe()
        peers = observed["status"]["peers"]
        remote_hello = next(
            hello
            for peer in peers
            for hello in peer["hellos"]
            if hello["body"]["node"] == remote.node_sha256
        )
        self.local_boot = local_status["boot_id"]
        self.remote_boot = remote_hello["body"]["boot_id"]
        self.carrier = NativeCarrier(
            socket_path=local.socket_path,
            owner_uid=local.owner_uid,
            expected_node=local.node_sha256,
            configuration_sha256=local.configuration_sha256,
            selected_scope=self.scope,
            expected_boot=self.local_boot,
        )
        self.carrier.exchange("status")
        self.endpoint = Endpoint(
            self.carrier,
            peer_boots={local.node_sha256: self.local_boot, remote.node_sha256: self.remote_boot},
            poll_interval=0.001,
        )
        self.last_health = 0.0
        self.connection_id = uuid4()
        self.last_proof: dict[str, Any] | None = None

    def observe(self) -> dict[str, Any]:
        relay_status = native_client("relay_status").relay_status

        return dict(
            relay_status(
                socket_path=self.relay_socket,
                selected_scope=self.scope,
                expected_peer=self.relay_peer_id,
                configuration_sha256=self.relay_configuration_sha256,
                peer_nodes={self.remote_peer_id: [self.remote.node_sha256]},
            )
        )

    def call(self, method: str, params: dict[str, Any]) -> Any:
        streaming = method.startswith("stream.")
        now = time.monotonic()
        if not streaming or now - self.last_health >= 0.25:
            self.carrier.exchange("status")
            self.observe()
            self.last_health = now
        # Short stream replies keep the existing bounded replay cache available
        # at native frame rates. No unknown input is retried on another route.
        response = self.endpoint.call(
            self.remote.node_sha256, method, params, timeout=1 if streaming else 15
        )
        if response.packet["ok"] is not True:
            raise ScopeDeniedError("The remote native controller refused this exact request")
        return response

    def qualify(
        self,
        *,
        context: WorkspaceContext,
        node_id: UUID,
        target_workspace_id: UUID,
        prepare_receipt_sha256: str,
        environment_sha256: str,
    ) -> dict[str, Any]:
        verify_status = native_client("native_host").verify_status

        challenge = secrets.token_hex(32)
        response = self.call(
            "host.qualify",
            {
                "challenge": challenge,
                "workspaceId": str(target_workspace_id),
                "nodeId": str(node_id),
                "environmentSha256": environment_sha256,
            },
        )
        result = response.result
        if (
            set(result) != {"nativeStatus", "environmentSha256", "capabilities"}
            or result["environmentSha256"] != environment_sha256
        ):
            raise StateMismatchError("Remote qualification differs from the installed environment")
        pins = self.remote.options()
        del pins["socket_path"], pins["owner_uid"]
        body = verify_status(result["nativeStatus"], challenge=challenge, **pins)
        if (
            body["boot_id"] != self.remote_boot
            or body["policy"]["workspace_id"] != str(target_workspace_id)
            or body["policy"]["node_id"] != str(node_id)
        ):
            raise StateMismatchError("Remote identity restarted or refers to another workspace")
        now = datetime.now(UTC)
        selected = {
            "schema": "potbot.remote-connection-receipt/1",
            "nodeId": str(node_id),
            "workspaceId": str(context.workspace_id),
            "principalId": str(context.principal_id),
            "targetWorkspaceId": str(target_workspace_id),
            "prepareReceiptSha256": prepare_receipt_sha256,
            "connectionId": str(self.connection_id),
            "operatorSha256": self.local.operator_sha256,
            "localNodeSha256": self.local.node_sha256,
            "remoteNodeSha256": self.remote.node_sha256,
            "localBootId": self.local_boot,
            "remoteBootId": self.remote_boot,
            "peerId": self.remote_peer_id,
            "transport": "tcp/noise/yamux/gossipsub",
            "challengeSha256": content_hash(response.request),
            "environmentSha256": environment_sha256,
            "observedAt": now.isoformat(),
            "expiresAt": (now + timedelta(seconds=30)).isoformat(),
            "capabilities": result["capabilities"],
        }
        self.last_proof = receipt(
            selected,
            context=context,
            node_id=str(node_id),
            target_id=str(target_workspace_id),
            prepare_receipt_sha256=prepare_receipt_sha256,
        )
        return self.last_proof
