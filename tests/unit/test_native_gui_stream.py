"""Native stream permissions/chunk order; synthetic socket and Root-file doubles."""

import base64
from collections import deque
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.controller.remote_applications import control
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError
from potbot.tools.native_gui_stream import NativeGuiStream
from potbot.tools.native_remote_services import canonical
from potbot.tools.native_xpra_guard import NativeInputGate
from potbot.tools.remote_workspace_runner import control_lease
from tests.test_remote_execution import remote_effect as remote_effect


@pytest.fixture
def viewer(remote_effect):
    authority, grant, _effect, now = remote_effect
    grant = replace(
        grant,
        permissions=(
            "workspace.inspect",
            "apps.view",
            "apps.input",
            "apps.launch",
            "apps.terminate",
        ),
    )
    profile = SimpleNamespace(
        context=WorkspaceContext(authority.source_workspace_id, grant.principal_id),
        value={
            "workspace_id": str(authority.source_workspace_id),
            "principal_id": str(grant.principal_id),
            "source_node_id": str(authority.source_node_id),
            "node_id": str(authority.node_id),
            "target_workspace_id": str(authority.workspace_id),
        },
    )
    state = {
        "grant": grant,
        "now": now,
        "input": None,
        "closed": False,
        "sent": [],
        "received": deque(),
    }
    epoch, boot, stream_id = (str(uuid4()) for _ in range(3))

    def authorize(value, permission):
        control_lease(
            value,
            authority,
            authority.source_syn_sha256,
            state["grant"],
            permission=permission,
            now=state["now"],
        )

    gui = {
        "guiEpoch": epoch,
        "kernelBootId": boot,
        "workspaceId": str(authority.workspace_id),
        "nodeId": str(authority.node_id),
    }

    def clear():
        state["input"] = None

    def receive(**kwargs):
        if state["received"]:
            return state["received"].popleft()
        raise TimeoutError

    upstream = SimpleNamespace(
        recv=receive, send=state["sent"].append, close=lambda: state.update(closed=True)
    )
    display = SimpleNamespace(
        profile=SimpleNamespace(sha256="89" * 32),
        clear_input=clear,
        install_input=lambda value: state.update(input=value),
        snapshot=lambda: gui,
    )
    server = NativeGuiStream(display, authorize)
    view_lease = control(profile, grant, "apps.view")
    state["now"] = datetime.fromisoformat(view_lease["issuedAt"])
    server.stream = {
        "id": stream_id,
        "gui": gui,
        "lease": view_lease,
        "input": None,
        "sequence": 0,
        "upstream": upstream,
        "pending": b"",
    }
    gate = NativeInputGate(
        Path.cwd() / "synthetic-root-input.json",
        workspace_id=str(authority.workspace_id),
        node_id=str(authority.node_id),
        gui_epoch=epoch,
        configuration_sha256="89" * 32,
        boot_id=boot,
        reader=lambda path: canonical(state["input"]),
        clock=lambda: state["now"],
    )

    def packet(sequence=1, raw=b"", input=False):
        input_lease = control(profile, grant, "apps.input") if input else None
        if input_lease is not None:
            input_lease.update(issuedAt=view_lease["issuedAt"], expiresAt=view_lease["expiresAt"])
        return {
            "streamId": stream_id,
            "sequence": sequence,
            "lease": view_lease,
            "inputLease": input_lease,
            "data": base64.b64encode(raw).decode(),
        }

    return server, state, gate, packet, profile, grant


def test_binary_chunks_preserve_order_without_replaying_input_or_exceeding_native_bound(viewer):
    server, state, _gate, packet, _profile, _grant = viewer
    outgoing = bytes(range(256)) * 31
    state["received"].append(outgoing)
    first = server.exchange(packet(raw=b"opaque-xpra-client-hello"))
    second = server.exchange(packet(sequence=2))
    assert base64.b64decode(first["data"]) + base64.b64decode(second["data"]) == outgoing
    assert len(base64.b64decode(first["data"])) == 4096 and first["more"] and not second["more"]
    assert state["sent"] == [b"opaque-xpra-client-hello"]
    with pytest.raises(ScopeDeniedError):
        server.exchange(packet(sequence=2, raw=b"must-not-replay"))
    assert state["sent"] == [b"opaque-xpra-client-hello"]


def test_only_separate_current_input_authority_installs_a_bounded_guard_lease(viewer):
    server, state, gate, packet, _profile, _grant = viewer
    assert server.exchange(packet())["viewOnly"] and not gate.allowed()
    assert not server.exchange(packet(sequence=2, input=True))["viewOnly"] and gate.allowed()
    assert (
        state["input"]["streamId"] == server.stream["id"]
        and state["input"]["permission"] == "apps.input"
    )
    server.input(
        {
            key: value
            for key, value in packet(sequence=3).items()
            if key in {"streamId", "lease", "inputLease"}
        }
    )
    assert server.public()["sequence"] == 2 and not state["input"] and not gate.allowed()
    assert state["sent"] == []


def test_view_expiry_and_grant_revocation_clear_input_and_close_only_the_stream(viewer):
    server, state, gate, packet, _profile, grant = viewer
    server.exchange(packet(input=True))
    assert gate.allowed()
    state["grant"] = replace(grant, revoked=True, revision=2, revocation_generation=2)
    server.tick()
    assert state["closed"] and not server.active and not gate.allowed()
    assert state["sent"] == []


def test_expired_input_is_removed_without_waiting_for_another_browser_packet(viewer):
    server, state, gate, packet, _profile, _grant = viewer
    server.exchange(packet(input=True))
    state["now"] += timedelta(seconds=26)
    server.tick()
    assert not gate.allowed() and not server.active and state["closed"]


def test_another_viewer_cannot_take_over_a_live_original_stream(viewer):
    server, state, gate, packet, _profile, _grant = viewer
    selected = packet(input=True)
    server.exchange(selected)
    with pytest.raises(ScopeDeniedError):
        server.open(str(uuid4()), server.stream["gui"]["guiEpoch"], selected["lease"])
    assert gate.allowed() and not state["closed"]
    detached = server.close(selected["streamId"], selected["lease"])
    assert detached["state"] == "detached" and detached["applicationsStopped"] is False
    assert not gate.allowed() and state["closed"]
