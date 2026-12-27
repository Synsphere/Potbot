import json
import time
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.api.native_applications import ApplicationError
from potbot.api.native_approvals import Approvals
from potbot.desktop_state import WEB_UI_URL, XPRA_PORT

WORK = str(uuid4())
ROW = {
    "id": "a" * 32,
    "kind": "browser.private_signin",
    "state": "pending",
    "revision": 0,
    "origin": "https://fixture.example",
    "sessionId": "b" * 32,
    "agentId": str(uuid4()),
    "accountId": str(uuid4()),
    "taskSha256": "c" * 64,
    "postPaths": [],
    "maxPosts": 0,
    "readAfterSignIn": True,
    "expiresAt": int(time.time()) + 300,
}
ACTIVE = {**ROW, "state": "active", "revision": 1}
TICKET = {
    "approvalId": ROW["id"],
    "workspaceId": WORK,
    "agentId": ROW["agentId"],
    "sessionId": ROW["sessionId"],
    "origin": ROW["origin"],
    "revision": 2,
    "wsUrl": f"ws://127.0.0.1:{XPRA_PORT}/v1/xpra/agent/ws?ticket=" + "A" * 43,
    "inputToken": "B" * 43,
    "ownerControl": False,
}


def inbox(row):
    return {
        "workspaceId": WORK,
        "browsers": [],
        "privateSignIns": [row],
        "unavailable": [],
        "tools": [],
        "standing": [],
    }


class Relay:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.client = Approvals(lambda: WORK, self.send)

    def send(self, method, url, headers, body):
        assert url.startswith(WEB_UI_URL + "/api/ui/approvals") or url.startswith(
            WEB_UI_URL + "/api/ui/tools/upgrades"
        )
        assert headers["X-Potbot-Workspace"] == WORK
        assert "Authorization" not in headers
        if method == "POST":
            assert headers["Origin"] == WEB_UI_URL
        self.calls.append((method, json.loads(body) if body else None))
        result = self.responses.pop(0)
        if isinstance(result, int):
            return result, b"{}"
        return 200, json.dumps(result).encode()


def test_approve_then_open_once_exact_original_browser():
    relay = Relay(inbox(ROW), inbox(ROW), ACTIVE, inbox(ACTIVE), TICKET)
    before = relay.client.inventory()
    active = relay.client.decide(before, before.rows[0], "signin_approve", confirmed=True)
    ticket = relay.client.open(WORK, active, confirmed=True)
    assert ticket.approval.id == ROW["id"] and ticket.approval.revision == 2
    assert ticket.approval.agent == ROW["agentId"]
    assert TICKET["inputToken"] not in repr(ticket) and TICKET["wsUrl"] not in repr(ticket)
    assert [body for method, body in relay.calls if method == "POST"] == [
        {"decision": "signin_approve", "revision": 0, "confirm": True},
        {"decision": "signin_open", "revision": 1, "confirm": True},
    ]
    with pytest.raises(ApplicationError):
        relay.client.input(ticket, {"kind": "key", "key": "Enter"})


def test_stale_or_unconfirmed_does_not_dispatch():
    relay = Relay(inbox(ROW), inbox({**ROW, "revision": 1}))
    before = relay.client.inventory()
    with pytest.raises(ApplicationError):
        relay.client.decide(before, before.rows[0], "signin_approve", confirmed=False)
    with pytest.raises(ApplicationError):
        relay.client.decide(before, before.rows[0], "signin_approve", confirmed=True)
    assert all(m == "GET" for m, _ in relay.calls)


@pytest.mark.parametrize(
    "change",
    [
        {"agentId": str(uuid4())},
        {"sessionId": "f" * 32},
        {"workspaceId": str(uuid4())},
        {"wsUrl": "ws://evil.example/v1/xpra/agent/ws?ticket=" + "A" * 43},
        {"revision": 9},
    ],
)
def test_foreign_private_ticket_rejected_without_retry(change):
    relay = Relay(inbox(ACTIVE), inbox(ACTIVE), {**TICKET, **change})
    row = relay.client.inventory().rows[0]
    with pytest.raises(ApplicationError):
        relay.client.open(WORK, row, confirmed=True)
    assert sum(m == "POST" for m, _ in relay.calls) == 1


def test_failed_approval_does_not_open():
    relay = Relay(inbox(ROW), inbox(ROW), 409)
    before = relay.client.inventory()
    with pytest.raises(ApplicationError):
        relay.client.decide(before, before.rows[0], "signin_approve", confirmed=True)
    assert sum(m == "POST" for m, _ in relay.calls) == 1


@pytest.mark.parametrize("via_notification", [False, True])
def test_native_panel_approval_reveals_and_opens_original(monkeypatch, via_notification):
    from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

    from potbot.api.native_approvals import Inbox, parse_private
    from potbot.desktop_approvals import create_approvals_widget

    app = QApplication.instance() or QApplication([])
    window = QMainWindow()
    row = parse_private(ROW)
    active = replace(row, state="active", revision=1)
    opened = []
    signals = []
    client = SimpleNamespace(
        inventory=lambda: Inbox(WORK, (row,), ()), decide=lambda *args, **kwargs: active
    )

    class Viewer:
        closed = False
        docks = {}
        server = SimpleNamespace(
            private_ticket=None, connected=SimpleNamespace(is_set=lambda: False)
        )

        def close(self):
            self.closed = True

    monkeypatch.setattr(
        "potbot.desktop_approvals.open_private_approval",
        lambda parent, service, workspace, approved: (
            opened.append((workspace, approved)) or Viewer()
        ),
    )
    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.StandardButton.Yes)
    panel = create_approvals_widget(window, client=client)
    window.setCentralWidget(panel)
    panel.pendingFound.connect(lambda: signals.append(True))
    panel.online = True
    panel.display(Inbox(WORK, (row,), ()))
    assert signals == [True] and panel.approve.text() == "Approve and open private browser"
    if via_notification:
        panel.review_notification()
    else:
        panel.confirm("approve")
    deadline = time.monotonic() + 3
    while not opened and time.monotonic() < deadline:
        panel.tick()
        app.processEvents()
        time.sleep(0.01)
    assert opened == [(WORK, active)]
    assert panel.viewer is not None and not panel.text_button.isEnabled()
    panel.close()
    window.close()


def test_native_tool_review_and_standing_revocation():
    tool = {
        "id": str(uuid4()),
        "workspaceId": WORK,
        "state": "awaiting_approval",
        "revision": 0,
        "slug": "fixture-tool",
        "oldCommit": None,
        "newCommit": "a" * 40,
        "suiteSha256": "b" * 64,
        "evidenceSha256": "c" * 64,
        "passedTests": 2,
        "tests": [
            {"name": "smoke", "kind": "smoke", "elapsedMs": 1, "passed": True},
            {"name": "unit-test", "kind": "unit", "elapsedMs": 2, "passed": True},
        ],
    }
    standing = {"id": "e" * 32, "host": "fixture.example", "revision": 0}
    snap = {**inbox(ROW), "tools": [tool], "standing": [standing]}
    relay = Relay(
        snap,
        snap,
        {**tool, "state": "approved", "revision": 1},
        snap,
        snap,
        {**standing, "state": "revoked", "revision": 1},
    )
    before = relay.client.inventory()
    row = next(x for x in before.rows if x.kind == "tool.activation")
    assert relay.client.decide(before, row, "tool_approve", confirmed=True).state == "approved"
    before = relay.client.inventory()
    row = next(x for x in before.rows if x.kind == "browser.standing")
    assert relay.client.decide(before, row, "revoke", confirmed=True).state == "revoked"
    assert [b for m, b in relay.calls if m == "POST"] == [
        {"revision": 0, "evidenceSha256": "c" * 64},
        {"decision": "revoke", "revision": 0, "confirm": True},
    ]


def test_native_private_viewer_uses_exact_python_ticket(monkeypatch):
    from potbot.api import home_viewer

    relay = Relay(inbox(ACTIVE), inbox(ACTIVE), TICKET)
    row = relay.client.inventory().rows[0]
    server_holder = []

    class FakeServer:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    monkeypatch.setattr(home_viewer, "HomeServer", FakeServer)

    def stream(parent, workspace, label, epoch, factory, open_stream):
        assert workspace == WORK and label == "Private sign-in"
        server = factory()
        server_holder.append(server)
        assert server.private_ticket is None
        client, doc = open_stream()
        assert client is None and doc == {"guiEpoch": epoch}
        assert server.ticket_url() == TICKET["wsUrl"]
        assert server.private_ticket.input_token == TICKET["inputToken"]
        return "viewer"

    monkeypatch.setattr(home_viewer, "create_window_stream", stream)
    assert home_viewer.open_private_approval(None, relay.client, WORK, row) == "viewer"
    assert len(server_holder) == 1 and sum(m == "POST" for m, _ in relay.calls) == 1


def test_interactive_ticket_only_with_nonzero_approved_submission():
    active = {**ACTIVE, "postPaths": ["/login"], "maxPosts": 1}
    result = {**TICKET, "ownerControl": True}
    relay = Relay(inbox(active), inbox(active), result)
    row = relay.client.inventory().rows[0]
    ticket = relay.client.open(WORK, row, confirmed=True)
    assert ticket.owner_control
    with pytest.raises(ApplicationError):
        relay.client.input(ticket, {"kind": "key", "key": "Enter"})
    relay = Relay(inbox(ACTIVE), inbox(ACTIVE), result)
    with pytest.raises(ApplicationError):
        relay.client.open(WORK, relay.client.inventory().rows[0], confirmed=True)


def test_native_inventory_prompts_without_tray_and_deduplicates(monkeypatch):
    from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

    from potbot.api.native_approvals import Inbox, parse_private
    from potbot.desktop_approvals import create_approvals_widget

    app = QApplication.instance() or QApplication([])
    window = QMainWindow()
    row = parse_private(ROW)
    snapshot = Inbox(WORK, (row,), ())
    opened = []
    decisions = []
    client = SimpleNamespace(
        inventory=lambda: snapshot,
        decide=lambda *args, **kwargs: decisions.append(args),
    )

    def decline(box):
        opened.append(box.windowTitle())
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "exec", decline)
    panel = create_approvals_widget(window, client=client)
    window.setCentralWidget(panel)
    panel.online = True
    panel.display(snapshot)
    # Tray signal arriving before the queued native dialog must not duplicate it.
    panel.review_notification()
    app.processEvents()
    assert opened == ["Confirm exact Potbot approval"]
    assert decisions == []
    panel.display(snapshot)
    app.processEvents()
    assert len(opened) == 1 and not decisions
    panel.close()
    window.close()


def test_native_queued_prompt_does_not_review_replaced_selection(monkeypatch):
    from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

    from potbot.api.native_approvals import Inbox, parse_private
    from potbot.desktop_approvals import create_approvals_widget

    app = QApplication.instance() or QApplication([])
    window = QMainWindow()
    row = parse_private(ROW)
    opened = []
    client = SimpleNamespace(inventory=lambda: Inbox(WORK, (), ()))
    monkeypatch.setattr(
        QMessageBox, "exec", lambda box: opened.append(box) or QMessageBox.StandardButton.No
    )
    panel = create_approvals_widget(window, client=client)
    window.setCentralWidget(panel)
    panel.online = True
    panel.display(Inbox(WORK, (row,), ()))
    # No stale modal or decision if the request has disappeared before display.
    panel.display(Inbox(WORK, (), ()))
    app.processEvents()
    assert not opened
    panel.close()
    window.close()


def test_private_view_inventory_probe_pause_and_exact_reverification(monkeypatch):
    import threading
    from unittest.mock import Mock

    from PySide6.QtWidgets import QApplication, QMainWindow

    from potbot.api.native_approvals import Inbox, parse_private
    from potbot.desktop_approvals import create_approvals_widget

    app = QApplication.instance() or QApplication([])
    window = QMainWindow()
    row = replace(parse_private(ROW), state="active", revision=1, expires=int(time.time()) + 60)
    snap = Inbox(WORK, (row,), ())
    client = SimpleNamespace(inventory=lambda: snap)
    panel = create_approvals_widget(window, client=client)
    window.setCentralWidget(panel)
    panel.online = True
    connected = threading.Event()
    connected.set()
    viewer = SimpleNamespace(
        closed=False,
        docks={},
        server=SimpleNamespace(
            connected=connected,
            private_ticket=SimpleNamespace(workspace=WORK, approval=row, owner_control=True),
        ),
        suspend_input=Mock(),
        close=Mock(),
        show_windows=Mock(),
    )
    panel.viewer = viewer
    panel.viewer_deadline = time.monotonic() + 60
    panel.readiness(False, True)
    viewer.suspend_input.assert_called_once_with(True)
    viewer.close.assert_not_called()
    assert panel.viewer is viewer and not panel.online
    panel.readiness(True, True)
    # The health probe alone never restores input.
    viewer.suspend_input.assert_called_once_with(True)
    deadline = time.monotonic() + 3
    while panel.inventory_paused_at is not None and time.monotonic() < deadline:
        panel.tick()
        app.processEvents()
        time.sleep(0.01)
    assert viewer.suspend_input.call_count == 2
    viewer.suspend_input.assert_called_with(False)
    assert panel.viewer is viewer
    panel.readiness(True, False)
    viewer.close.assert_called_once()
    assert panel.viewer is None
    panel.close()
    window.close()


def test_private_view_unconfirmed_inventory_closes_after_bound(monkeypatch):
    import threading
    from unittest.mock import Mock

    from PySide6.QtWidgets import QApplication, QMainWindow

    from potbot.desktop_approvals import create_approvals_widget

    app = QApplication.instance() or QApplication([])
    window = QMainWindow()
    panel = create_approvals_widget(window, client=SimpleNamespace())
    panel.online = True
    viewer = SimpleNamespace(
        closed=False,
        docks={},
        server=SimpleNamespace(connected=threading.Event(), private_ticket=None),
        suspend_input=Mock(),
        close=Mock(),
    )
    panel.viewer = viewer
    panel.viewer_deadline = time.monotonic() + 60
    panel.readiness(False, True)
    panel.inventory_paused_at = time.monotonic() - 11
    panel.tick()
    viewer.close.assert_called_once()
    assert panel.viewer is None
    panel.close()
    window.close()
    app.processEvents()


def native_row():
    return {
        "mode": "owner-native-connect-v1",
        "workspaceId": WORK,
        "id": "9" * 32,
        "sessionId": "8" * 32,
        "accountId": str(uuid4()),
        "taskSha256": "a" * 64,
        "primaryHost": "fixture.example",
        "hosts": ["fixture.example", "accounts.example"],
        "tlsPort": 443,
        "ownerOnly": True,
        "opaqueTls": True,
        "pathAndMethodRestrictions": False,
        "remember": False,
        "agentAccess": False,
        "expiresAt": time.time() + 240,
        "scopeSha256": "b" * 64,
        "revision": 0,
        "state": "pending",
    }


def native_inbox(row):
    return {**inbox(ROW), "privateSignIns": [], "nativeOwnerSignIns": [row]}


def test_native_owner_scope_review_never_reuses_legacy_approval():
    raw = native_row()
    active = {**raw, "state": "active", "revision": 1}
    relay = Relay(native_inbox(raw), native_inbox(raw), active)
    before = relay.client.inventory()
    row = before.rows[0]
    assert row.native_hosts == tuple(raw["hosts"]) and row.scope_digest == raw["scopeSha256"]
    for decision in ("approve_always", "signin_approve", "approve"):
        with pytest.raises(ApplicationError):
            relay.client.decide(before, row, decision, confirmed=True)
    with pytest.raises(ApplicationError):
        relay.client.decide(before, row, "approve-opaque-host-scope", confirmed=False)
    actual = relay.client.decide(before, row, "approve-opaque-host-scope", confirmed=True)
    assert actual.state == "active"
    assert [body for method, body in relay.calls if method == "POST"] == [
        {
            "decision": "approve-opaque-host-scope",
            "revision": 0,
            "scopeSha256": raw["scopeSha256"],
            "confirm": True,
        }
    ]
    with pytest.raises(ApplicationError):
        relay.client.open(WORK, actual, confirmed=True)


def test_native_owner_scope_change_refuses_before_dispatch():
    raw = native_row()
    relay = Relay(native_inbox(raw), native_inbox({**raw, "hosts": ["fixture.example"]}))
    before = relay.client.inventory()
    with pytest.raises(ApplicationError):
        relay.client.decide(before, before.rows[0], "approve-opaque-host-scope", confirmed=True)
    assert all(m == "GET" for m, _ in relay.calls)


@pytest.mark.parametrize(
    "altered",
    [
        {"remember": True},
        {"agentAccess": True},
        {"hosts": ["fixture.example", "*.example"]},
        {"scopeSha256": "x"},
        {"expiresAt": float("inf")},
    ],
)
def test_native_owner_parser_rejects_unbounded_claims(altered):
    from potbot.api.native_approvals import parse_native_owner

    with pytest.raises(ApplicationError):
        parse_native_owner({**native_row(), **altered}, WORK)


def test_native_panel_shows_distinct_scope_and_never_opens_legacy_view(monkeypatch):
    from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

    from potbot.api.native_approvals import Inbox, parse_native_owner
    from potbot.desktop_approvals import create_approvals_widget

    app = QApplication.instance() or QApplication([])
    window = QMainWindow()
    raw = native_row()
    row = parse_native_owner(raw, WORK)
    observed = Inbox(WORK, (row,), ())
    calls = []

    def decide(inbox, selected, choice, *, confirmed):
        calls.append((inbox, selected, choice, confirmed))
        return replace(row, state="active", revision=1)

    client = SimpleNamespace(inventory=lambda: observed, decide=decide)
    monkeypatch.setattr(
        "potbot.desktop_approvals.open_private_approval",
        lambda *a: pytest.fail("must not open legacy view"),
    )

    opened = []

    def native_view(parent, service, workspace, selected):
        opened.append((workspace, selected))
        raise RuntimeError("synthetic stop after the exact native-viewer request")

    monkeypatch.setattr("potbot.desktop_approvals.open_native_owner_approval", native_view)

    def confirm(box):
        assert "accounts.example" in box.text()
        assert "paths and HTTP methods cannot be restricted" in box.text()
        assert box.defaultButton() == box.button(QMessageBox.StandardButton.No)
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "exec", confirm)
    panel = create_approvals_widget(window, client=client)
    window.setCentralWidget(panel)
    panel.online = True
    panel.display(observed)
    assert not panel.always.isEnabled()
    panel.confirm("always")
    assert not calls
    panel.confirm("approve")
    deadline = time.monotonic() + 3
    while not opened and time.monotonic() < deadline:
        panel.tick()
        app.processEvents()
        time.sleep(0.01)
    assert calls == [(observed, row, "approve-opaque-host-scope", True)]
    assert opened == [(WORK, replace(row, state="active", revision=1))]
    assert panel.viewer is None
    panel.close()
    window.close()


def test_exact_native_viewer_ticket_not_agent_ticket():
    raw = {**native_row(), "state": "active", "revision": 1}
    reply = {
        "approvalId": raw["id"],
        "workspaceId": WORK,
        "revision": 1,
        "scopeSha256": raw["scopeSha256"],
        "wsUrl": f"ws://127.0.0.1:{XPRA_PORT}/v1/xpra/native-owner/ws?ticket=" + "a" * 43,
        "ownerControl": True,
    }
    relay = Relay(native_inbox(raw), native_inbox(raw), reply)
    before = relay.client.inventory()
    ticket = relay.client.open_native(WORK, before.rows[0], confirmed=True)
    assert ticket.owner_control and ticket.approval == before.rows[0]
    assert [body for method, body in relay.calls if method == "POST"] == [
        {
            "decision": "open-native-owner",
            "revision": 1,
            "scopeSha256": raw["scopeSha256"],
            "confirm": True,
        }
    ]


def test_native_viewer_rejects_generic_agent_ticket():
    raw = {**native_row(), "state": "active", "revision": 1}
    reply = {
        "approvalId": raw["id"],
        "workspaceId": WORK,
        "revision": 1,
        "scopeSha256": raw["scopeSha256"],
        "wsUrl": f"ws://127.0.0.1:{XPRA_PORT}/v1/xpra/agent/ws?ticket=" + "a" * 43,
        "ownerControl": True,
    }
    relay = Relay(native_inbox(raw), native_inbox(raw), reply)
    before = relay.client.inventory()
    with pytest.raises(ApplicationError):
        relay.client.open_native(WORK, before.rows[0], confirmed=True)


def _native_prepared_row(setup):
    return {
        "mode": "owner-native-connect-v1",
        "workspaceId": setup.workspace,
        "sessionId": setup.session,
        "accountId": setup.account,
        "taskSha256": setup.task_digest,
        "primaryHost": setup.primary_host,
        "hosts": list(setup.hosts),
        "tlsPort": 443,
        "ownerOnly": True,
        "opaqueTls": True,
        "pathAndMethodRestrictions": False,
        "remember": False,
        "agentAccess": False,
        "expiresAt": time.time() + 300,
        "id": "d" * 32,
        "scopeSha256": "f" * 64,
        "revision": 0,
        "state": "pending",
    }


def test_native_prepare_exact_scope_is_pending_only():
    from potbot.api.native_approvals import Approvals

    principal = str(uuid4())
    account = str(uuid4())
    sent = []

    def transport(method, url, headers, body):
        sent.append((method, url, headers, json.loads(body)))
        assert url == WEB_UI_URL + "/api/ui/approvals/prepare-native-owner"
        assert method == "POST" and "Authorization" not in headers
        return 200, json.dumps(_native_prepared_row(setup)).encode()

    service = Approvals(lambda: WORK, transport, lambda: principal)
    setup = service.native_setup(
        url="https://fixture.example/login",
        hosts=("fixture.example", "auth.fixture.example"),
        account=account,
        purpose="Read the release list",
    )
    assert not sent and setup.workspace == WORK and setup.principal == principal
    assert "Read the release list" not in repr(setup)
    with pytest.raises(ApplicationError):
        service.prepare_native(setup, confirmed=False)
    assert not sent
    row = service.prepare_native(setup, confirmed=True)
    assert row.state == "pending" and row.kind == "browser.native_owner" and len(sent) == 1
    assert sent[0][3] == setup.command()
    service.principal = lambda: str(uuid4())
    with pytest.raises(ApplicationError):
        service.prepare_native(setup, confirmed=True)
    assert len(sent) == 1


@pytest.mark.parametrize(
    "url,hosts",
    [
        ("https://fixture.example/login?secret=x", ("fixture.example",)),
        ("https://fixture.example/login", ("auth.fixture.example",)),
        ("http://fixture.example/", ("fixture.example",)),
        ("https://127.0.0.1/", ("127.0.0.1",)),
    ],
)
def test_native_setup_rejects_nonexact_destination(url, hosts):
    client = Approvals(
        lambda: WORK, lambda *_: pytest.fail("unexpected request"), lambda: str(uuid4())
    )
    with pytest.raises(ApplicationError):
        client.native_setup(url=url, hosts=hosts, account=str(uuid4()), purpose="Read account")


def test_native_setup_button_queues_review_without_approval(monkeypatch):
    from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

    from potbot.api.native_approvals import Inbox, parse_native_owner
    from potbot.desktop_approvals import create_approvals_widget

    app = QApplication.instance() or QApplication([])
    window = QMainWindow()
    principal = str(uuid4())
    builder = Approvals(
        lambda: WORK, lambda *_: pytest.fail("unexpected transport"), lambda: principal
    )
    setup = builder.native_setup(
        url="https://fixture.example/login",
        hosts=("fixture.example",),
        account=str(uuid4()),
        purpose="Read account",
    )
    row = parse_native_owner(_native_prepared_row(setup), WORK)
    prepared = []
    decisions = []
    notifications = []

    def prepare(record, *, confirmed):
        assert confirmed and record == setup
        prepared.append(record)
        return row

    client = SimpleNamespace(
        prepare_native=prepare,
        inventory=lambda: Inbox(WORK, (row,) if prepared else (), ()),
        decide=lambda *args, **kwargs: decisions.append((args, kwargs)),
    )
    monkeypatch.setattr("potbot.desktop_approvals.native_setup_dialog", lambda *_: setup)
    monkeypatch.setattr(QMessageBox, "exec", lambda _: QMessageBox.StandardButton.No)
    panel = create_approvals_widget(window, client=client)
    window.setCentralWidget(panel)
    panel.pendingFound.connect(lambda: notifications.append(True))
    panel.online = True
    panel.display(Inbox(WORK, (), ()))
    assert panel.prepare_button.isEnabled()
    panel.prepare_button.click()
    deadline = time.monotonic() + 3
    while not notifications and time.monotonic() < deadline:
        panel.tick()
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    assert prepared == [setup] and notifications == [True] and not decisions
    assert panel.selected() == row and panel.approve.text() == "Approve and open native sign-in"
    assert panel.viewer is None
    panel.close()
    window.close()
