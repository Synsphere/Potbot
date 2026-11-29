"""Home disconnect/input uncertainty using real grants and synthetic route RPC."""

import base64
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.controller.remote_applications import RemoteApplications
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError
from tests.test_remote_execution import remote_effect as remote_effect


@pytest.fixture
def home_viewer(remote_effect, monkeypatch):
    authority, grant, _effect, _now = remote_effect
    grant = replace(grant, permissions=("apps.view", "apps.input"))
    context = WorkspaceContext(authority.source_workspace_id, grant.principal_id)
    profile = SimpleNamespace(
        context=context,
        sha256="ab" * 32,
        value={
            "workspace_id": str(context.workspace_id),
            "principal_id": str(context.principal_id),
            "source_node_id": str(authority.source_node_id),
            "node_id": str(authority.node_id),
            "target_workspace_id": str(authority.workspace_id),
        },
    )
    state = {"connected": True, "calls": [], "unknown_input": False, "grant": grant}
    connection_id, request_id, epoch = (str(uuid4()) for _ in range(3))

    class Route:
        def grant(self):
            return state["grant"]

        def call(self, method, params):
            state["calls"].append(method)
            if method == "stream.close":
                return SimpleNamespace(result={"streamId": params["streamId"], "state": "detached"})
            if method == "stream.input" and state["unknown_input"]:
                raise OSError("synthetic input acknowledgement missing")
            result = {
                "streamId": params["streamId"],
                "guiEpoch": epoch,
                "sequence": params.get("sequence", 0),
                "viewOnly": params.get("inputLease") is None,
                "expiresAt": params["lease"]["expiresAt"],
            }
            if method == "stream.exchange":
                result.update(data="", more=False)
            return SimpleNamespace(result=result)

    route = Route()
    service = RemoteApplications(None)

    def current(_context, _request):
        assert _context == context and _request == request_id
        if not state["connected"]:
            raise ScopeDeniedError("The original Home connection is disconnected")
        return {"receipt": {"connectionId": connection_id}}, profile, route

    monkeypatch.setattr(service, "_route", current)
    opened = service.open(context, request_id, epoch, "http://localhost:8765")
    token = {"streamId": opened["streamId"], "token": opened["token"]}
    return service, context, request_id, token, state


def test_home_disconnect_prevents_view_renewal_and_forwards_no_further_input(home_viewer):
    service, context, request_id, token, state = home_viewer
    state["connected"] = False
    service.viewers[token["streamId"]]["renew"] = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(ScopeDeniedError, match="disconnected"):
        service.exchange(
            context,
            request_id,
            {**token, "data": base64.b64encode(b"input").decode()},
            "http://localhost:8765",
        )
    assert state["calls"] == ["stream.open", "stream.close"]
    assert not service.viewers


def test_disconnected_home_connection_cannot_mint_a_fresh_input_lease(home_viewer):
    service, context, request_id, token, state = home_viewer
    state["connected"] = False
    with pytest.raises(ScopeDeniedError, match="disconnected"):
        service.input(context, request_id, {**token, "enabled": True}, "http://localhost:8765")
    assert state["calls"] == ["stream.open", "stream.close"]
    assert not service.viewers


def test_lost_input_acknowledgement_closes_original_viewer_and_never_replays_input(home_viewer):
    service, context, request_id, token, state = home_viewer
    state["unknown_input"] = True
    with pytest.raises(OSError, match="acknowledgement"):
        service.input(context, request_id, {**token, "enabled": True}, "http://localhost:8765")
    with pytest.raises(ScopeDeniedError):
        service.exchange(context, request_id, {**token, "data": ""}, "http://localhost:8765")
    assert state["calls"] == ["stream.open", "stream.input", "stream.close"]
    assert not service.viewers
