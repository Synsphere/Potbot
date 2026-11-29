"""Owner-reviewed application controls over the existing native route broker."""

from __future__ import annotations

import base64
import hmac
import os
import secrets
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from potbot.controller.live_configuration import require_owner
from potbot.controller.remote_use import RemoteUse
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import CapabilityUnavailableError, RevisionConflictError, ScopeDeniedError
from potbot.domain.remote_applications import LAUNCH, review, session
from potbot.domain.serialization import content_hash
from potbot.persistence.database import Database, idempotent_command
from potbot.syn_release.contracts import document, fields
from potbot.syn_release.remote_broker import NativeRouteProxy
from potbot.tools.native_remote_profile import NativeRemoteProfile, protected_bytes


def installed_profile(context: WorkspaceContext, node_id: str) -> NativeRemoteProfile:
    selected = os.environ.get("POTBOT_REMOTE_COG_CONFIG")
    if selected is None:
        raise CapabilityUnavailableError("Native remote application profiles are not installed")
    cohort = fields(document(protected_bytes(Path(selected))), {"profile", "profiles"})
    if (
        cohort["profile"] != "potbot.remote-cog-cohort/1"
        or type(cohort["profiles"]) is not list
        or not 1 <= len(cohort["profiles"]) <= 12
        or len(set(cohort["profiles"])) != len(cohort["profiles"])
    ):
        raise ScopeDeniedError("The native remote profile cohort is invalid")
    matches = []
    for value in cohort["profiles"]:
        profile = NativeRemoteProfile.read(Path(value))
        if profile.context == context and profile.value["node_id"] == node_id:
            matches.append(profile)
    if len(matches) != 1:
        raise ScopeDeniedError("No unique installed native application route matches this owner")
    return matches[0]


def control(profile: NativeRemoteProfile, grant: Any, permission: str) -> dict[str, Any]:
    now = datetime.now(UTC)
    value = profile.value
    grant.authorize(
        profile.context,
        target_workspace_id=UUID(value["target_workspace_id"]),
        permission=permission,
        expected_revision=grant.revision,
        revocation_generation=grant.revocation_generation,
        now=now,
    )
    return {
        "schema": "potbot.remote-control-lease/1",
        "leaseId": str(uuid4()),
        "sourceWorkspaceId": value["workspace_id"],
        "sourceNodeId": value["source_node_id"],
        "targetWorkspaceId": value["target_workspace_id"],
        "targetNodeId": value["node_id"],
        "principalId": value["principal_id"],
        "grantId": str(grant.id),
        "grantRevision": grant.revision,
        "revocationGeneration": grant.revocation_generation,
        "grantSha256": content_hash(grant.to_dict()),
        "permission": permission,
        "issuedAt": now.isoformat(),
        "expiresAt": min(now + timedelta(seconds=25), grant.expires_at).isoformat(),
    }


class RemoteApplications:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.use = RemoteUse(database)
        self.viewers: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()

    def _route(self, context: WorkspaceContext, request_id: str) -> tuple[Any, Any, Any]:
        connected, inventory = self.use._inventory(context, request_id)
        profile = installed_profile(context, connected["nodeId"])
        if (
            inventory is None
            or inventory["environmentSha256"] != profile.value["environment_sha256"]
            or connected["review"]["prepareReceiptSha256"]
            != profile.value["prepare_receipt_sha256"]
            or connected["targetWorkspaceId"] != profile.value["target_workspace_id"]
            or any(item["profileSha256"] != profile.sha256 for item in inventory["items"])
        ):
            raise ScopeDeniedError(
                "The native application route differs from its protected preparation"
            )
        return connected, profile, NativeRouteProxy(profile)

    def read(self, context: WorkspaceContext, request_id: str) -> dict[str, Any]:
        connected, profile, route = self._route(context, request_id)
        grant = route.grant()
        lease = control(profile, grant, "apps.view")
        sessions: list[dict[str, Any]] = []
        gui, maximum = None, None
        for offset in range(0, 32, 4):
            page = route.call("apps.list", {"lease": lease, "offset": offset, "limit": 4}).result
            if (
                set(page)
                != {"guiEpoch", "items", "offset", "total", "inputLeased", "maxSessionSeconds"}
                or type(page["total"]) is not int
                or not 0 <= page["total"] <= 32
                or page["offset"] != offset
                or type(page["items"]) is not list
                or len(page["items"]) > 4
                or type(page["maxSessionSeconds"]) is not int
                or not 60 <= page["maxSessionSeconds"] <= 86400
                or (gui is not None and gui != page["guiEpoch"])
            ):
                raise ScopeDeniedError("The native application inventory changed during readback")
            UUID(page["guiEpoch"])
            gui, maximum = page["guiEpoch"], page["maxSessionSeconds"]
            sessions.extend(session(row) for row in page["items"])
            if offset + 4 >= page["total"]:
                break
        recipes = [
            {
                "operationId": item["native"]["operation_id"],
                "name": item["name"],
                "version": item["version"],
                "installationSha256": item["native"]["installation_sha256"],
            }
            for item in profile.value["operations"]
            if item["kind"] == "application"
        ]
        return {
            "schema": "potbot.remote-applications/1",
            "workspaceId": str(context.workspace_id),
            "principalId": str(context.principal_id),
            "connectionRequestId": request_id,
            "connectionId": connected["receipt"]["connectionId"],
            "nodeId": connected["nodeId"],
            "profileSha256": profile.sha256,
            "environmentSha256": profile.value["environment_sha256"],
            "guiEpoch": gui,
            "maxSessionSeconds": maximum,
            "recipes": recipes,
            "sessions": sessions,
            "permissions": sorted(
                set(grant.permissions)
                & {"apps.view", "apps.input", "apps.launch", "apps.terminate"}
            ),
        }

    def command(self, context: WorkspaceContext, request_id: str, value: Any) -> dict[str, Any]:
        accepted = review(value)
        if accepted["connectionRequestId"] != request_id:
            raise ScopeDeniedError("Application review belongs to another connection")
        connected, profile, route = self._route(context, request_id)
        if (
            connected["nodeId"] != accepted["nodeId"]
            or connected["receipt"]["connectionId"] != accepted["connectionId"]
        ):
            raise RevisionConflictError("The native connection changed; review applications again")
        permission = "apps.launch" if accepted["action"] == "launch" else "apps.terminate"
        grant = route.grant()
        lease = control(profile, grant, permission)
        if accepted["action"] == "launch" and (
            accepted["profileSha256"] != profile.sha256
            or accepted["environmentSha256"] != profile.value["environment_sha256"]
            or not any(
                item["kind"] == "application"
                and item["native"]["operation_id"] == accepted["operationId"]
                and item["native"]["installation_sha256"] == accepted["installationSha256"]
                for item in profile.value["operations"]
            )
        ):
            raise ScopeDeniedError("The reviewed application is not installed on this native node")
        with self.database.transaction(context) as connection:
            require_owner(connection, context)
            # This transaction commits before native RPC; a lost HTTP reply
            # leaves the same human launch review recoverable at Home.
            idempotent_command(
                connection,
                context,
                "remote_applications/v1",
                str(context.principal_id) + ":" + accepted["requestId"],
                accepted,
                lambda: {"review": accepted},
            )
        if accepted["action"] == "launch":
            result = route.call(
                "apps.start",
                {
                    "launch": {
                        "schema": LAUNCH,
                        "sessionId": accepted["requestId"],
                        "lease": lease,
                        **{
                            key: accepted[key]
                            for key in (
                                "operationId",
                                "installationSha256",
                                "environmentSha256",
                                "guiEpoch",
                            )
                        },
                    }
                },
            ).result
        else:
            result = route.call(
                "apps.stop", {"sessionId": accepted["sessionId"], "lease": lease}
            ).result
        return {
            "schema": "potbot.remote-application-result/1",
            "workspaceId": str(context.workspace_id),
            "principalId": str(context.principal_id),
            "review": accepted,
            "session": session(result),
        }

    def status(self, context: WorkspaceContext, request_id: str, value: Any) -> dict[str, Any]:
        accepted = review(value)
        if accepted["connectionRequestId"] != request_id:
            raise ScopeDeniedError("Original application review belongs to another connection")
        with self.database.transaction(context) as connection:
            require_owner(connection, context)
            row = connection.execute(
                "SELECT result,request_hash FROM command_results WHERE workspace_id=%s "
                "AND principal_id=%s AND operation='remote_applications/v1' AND idempotency_key=%s",
                (
                    context.workspace_id,
                    context.principal_id,
                    str(context.principal_id) + ":" + accepted["requestId"],
                ),
            ).fetchone()
            if (
                row is None
                or row["result"] != {"review": accepted}
                or row["request_hash"] != content_hash(accepted)
            ):
                raise ScopeDeniedError("No matching retained original application command exists")
        connected, profile, route = self._route(context, request_id)
        if connected["nodeId"] != accepted["nodeId"]:
            raise ScopeDeniedError("The original application belongs to another native node")
        selected = (
            accepted["requestId"] if accepted["action"] == "launch" else accepted["sessionId"]
        )
        result = route.call(
            "apps.status",
            {"sessionId": selected, "lease": control(profile, route.grant(), "apps.view")},
        ).result
        return {
            "schema": "potbot.remote-application-result/1",
            "workspaceId": str(context.workspace_id),
            "principalId": str(context.principal_id),
            "review": accepted,
            "session": session(result),
        }

    def open(
        self, context: WorkspaceContext, request_id: str, epoch: str, origin: str
    ) -> dict[str, Any]:
        UUID(epoch)
        connected, profile, route = self._route(context, request_id)
        grant = route.grant()
        stream_id = str(uuid4())
        lease = control(profile, grant, "apps.view")
        result = route.call(
            "stream.open", {"streamId": stream_id, "guiEpoch": epoch, "lease": lease}
        ).result
        if (
            result.get("streamId") != stream_id
            or result.get("guiEpoch") != epoch
            or result.get("sequence") != 0
            or result.get("viewOnly") is not True
        ):
            raise ScopeDeniedError("The native viewer differs from this exact attachment")
        token = secrets.token_urlsafe(32)
        with self.lock:
            now = datetime.now(UTC)
            self.viewers = {key: row for key, row in self.viewers.items() if row["deadline"] > now}
            if len(self.viewers) >= 64:
                raise CapabilityUnavailableError("Native viewer admission is full")
            self.viewers[stream_id] = {
                "context": context,
                "request": request_id,
                "connectionId": connected["receipt"]["connectionId"],
                "profile": profile,
                "route": route,
                "grant": grant,
                "epoch": epoch,
                "origin": origin,
                "token": token,
                "deadline": now + timedelta(seconds=25),
                "renew": now + timedelta(seconds=8),
                "lease": lease,
                "inputLease": None,
                "sequence": 0,
            }
        return {
            "streamId": stream_id,
            "guiEpoch": epoch,
            "token": token,
            "expiresAt": lease["expiresAt"],
            "connectionId": connected["receipt"]["connectionId"],
            "viewOnly": True,
        }

    def _viewer(
        self, context: WorkspaceContext, request_id: str, value: Any, origin: str
    ) -> dict[str, Any]:
        if (
            type(value) is not dict
            or not isinstance(value.get("streamId"), str)
            or not isinstance(value.get("token"), str)
        ):
            raise ScopeDeniedError("The native viewer needs its original private ticket")
        state = self.viewers.get(value["streamId"])
        if (
            state is None
            or state["context"] != context
            or state["request"] != request_id
            or state["origin"] != origin
            or not hmac.compare_digest(state["token"], value["token"])
            or state["deadline"] <= datetime.now(UTC)
        ):
            raise ScopeDeniedError("The native viewer ticket expired or changed scope")
        return state

    def _refresh_viewer(self, state: dict[str, Any]) -> None:
        connected, profile, route = self._route(state["context"], state["request"])
        if (
            connected["receipt"]["connectionId"] != state["connectionId"]
            or profile.sha256 != state["profile"].sha256
        ):
            raise ScopeDeniedError("The viewer's original Home connection changed")
        state["route"], state["grant"] = route, route.grant()

    def _discard_viewer(self, stream_id: str, state: dict[str, Any]) -> None:
        self.viewers.pop(stream_id, None)
        try:
            # Release the ORIGINAL viewer with its retained authority. Closing
            # after Home disconnect must never mint another viewing/input lease.
            state["route"].call("stream.close", {"streamId": stream_id, "lease": state["lease"]})
        except Exception:
            # A partition is still bounded by the target's original lease.
            pass

    def input(
        self, context: WorkspaceContext, request_id: str, value: Any, origin: str
    ) -> dict[str, Any]:
        if set(value) != {"streamId", "token", "enabled"} or type(value["enabled"]) is not bool:
            raise ScopeDeniedError("Native input needs an explicit reviewed control request")
        with self.lock:
            state = self._viewer(context, request_id, value, origin)
            try:
                self._refresh_viewer(state)
                selected = (
                    control(state["profile"], state["grant"], "apps.input")
                    if value["enabled"]
                    else None
                )
                lease = control(state["profile"], state["grant"], "apps.view")
                # Only the stream pump consumes Xpra output bytes.
                result = (
                    state["route"]
                    .call(
                        "stream.input",
                        {
                            "streamId": value["streamId"],
                            "lease": lease,
                            "inputLease": selected,
                        },
                    )
                    .result
                )
                if (
                    result.get("streamId") != value["streamId"]
                    or result.get("guiEpoch") != state["epoch"]
                    or result.get("sequence") != state["sequence"]
                    or result.get("viewOnly") is not (selected is None)
                ):
                    raise ScopeDeniedError("The input acknowledgement changed its original viewer")
            except Exception:
                self._discard_viewer(value["streamId"], state)
                raise
            # Never let a lost input acknowledgement become an automatic input
            # retry through the next ordinary stream exchange.
            state["lease"], state["inputLease"] = lease, selected
            return dict(result)

    def _exchange(self, state: Any, raw: bytes) -> dict[str, Any]:
        now = datetime.now(UTC)
        stream_id = next(key for key, row in self.viewers.items() if row is state)
        try:
            if now >= state["renew"]:
                self._refresh_viewer(state)
                state["lease"] = control(state["profile"], state["grant"], "apps.view")
                if state["inputLease"] is not None:
                    state["inputLease"] = control(state["profile"], state["grant"], "apps.input")
                state["renew"] = now + timedelta(seconds=8)
            selected = {
                "streamId": stream_id,
                "sequence": state["sequence"] + 1,
                "lease": state["lease"],
                "inputLease": state["inputLease"],
                "data": base64.b64encode(raw).decode("ascii"),
            }
            result = state["route"].call("stream.exchange", selected).result
            if (
                set(result)
                != {"streamId", "guiEpoch", "sequence", "viewOnly", "expiresAt", "data", "more"}
                or result["streamId"] != selected["streamId"]
                or result["guiEpoch"] != state["epoch"]
                or result["sequence"] != selected["sequence"]
                or type(result["viewOnly"]) is not bool
                or type(result["more"]) is not bool
                or not isinstance(result["data"], str)
                or len(base64.b64decode(result["data"], validate=True)) > 4096
            ):
                raise ScopeDeniedError("Native viewer exchange changed its stream commitment")
        except Exception:
            self._discard_viewer(stream_id, state)
            raise
        state["sequence"] = result["sequence"]
        state["deadline"] = now + timedelta(seconds=25)
        return dict(result)

    def exchange(
        self, context: WorkspaceContext, request_id: str, value: Any, origin: str
    ) -> dict[str, Any]:
        if (
            set(value) != {"streamId", "token", "data"}
            or not isinstance(value["data"], str)
            or len(value["data"]) > 2732
        ):
            raise ScopeDeniedError("Native viewer input chunk exceeds its bound")
        raw = base64.b64decode(value["data"], validate=True)
        if len(raw) > 2048:
            raise ScopeDeniedError("Native viewer input chunk exceeds its bound")
        with self.lock:
            return self._exchange(self._viewer(context, request_id, value, origin), raw)

    def detach(
        self, context: WorkspaceContext, request_id: str, value: Any, origin: str
    ) -> dict[str, Any]:
        if set(value) != {"streamId", "token"}:
            raise ScopeDeniedError("Detach needs its original native viewer ticket")
        with self.lock:
            state = self._viewer(context, request_id, value, origin)
            self.viewers.pop(value["streamId"], None)
            return dict(
                state["route"]
                .call(
                    "stream.close",
                    {
                        "streamId": value["streamId"],
                        "lease": control(state["profile"], state["route"].grant(), "apps.view"),
                    },
                )
                .result
            )
