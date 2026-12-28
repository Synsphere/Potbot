"""Browser request approval is review-only until a protected exact decision."""

import json
import os
from types import SimpleNamespace

import pytest

from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.browser_approvals import BrowserApprovalInbox

SESSION = "a" * 32


def test_request_exposes_origin_not_path_or_secret_and_deduplicates():
    inbox = BrowserApprovalInbox()
    request = {"op": "navigate", "url": "https://distrokid.com/signin?token=secret-fixture"}
    inbox.request(SESSION, request)
    inbox.request(SESSION, request)
    rows = inbox.list()
    assert len(rows) == 1 and rows[0]["host"] == "distrokid.com"
    assert "secret-fixture" not in json.dumps(rows)
    assert rows[0]["state"] == "pending" and rows[0]["browserTtlSeconds"] == 600


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/",
        "https://user:pass@example.com/",
        "https://127.0.0.1/",
        "file:///home/test",
        "https://example.com:444/",
    ],
)
def test_never_request_for_invalid_origin(url):
    inbox = BrowserApprovalInbox()
    inbox.request(SESSION, {"op": "navigate", "url": url})
    assert inbox.list() == []


def test_exact_decision_consumption_and_no_replay():
    inbox = BrowserApprovalInbox()
    inbox.request(SESSION, {"op": "navigate", "url": "https://example.com/"})
    item = inbox.list()[0]
    with pytest.raises(StateMismatchError):
        inbox.decide(item["id"], 1, "approve")
    with pytest.raises(ScopeDeniedError):
        inbox.decide(item["id"], True, "approve")
    row = inbox.decide(item["id"], 0, "approve")
    assert row.host == "example.com" and row.state == "launching"
    with pytest.raises(StateMismatchError):
        inbox.decide(item["id"], 0, "approve")
    result = inbox.finish(row, "b" * 32)
    assert result["state"] == "approved" and result["approvedSessionId"] == "b" * 32
    assert inbox.list() == []


def test_expired_and_declined_cannot_be_replayed():
    now = [10.0]
    inbox = BrowserApprovalInbox(lambda: now[0])
    inbox.request(SESSION, {"op": "navigate", "url": "https://example.com/"})
    row = inbox.list()[0]
    now[0] += 301
    with pytest.raises(StateMismatchError):
        inbox.decide(row["id"], 0, "approve")
    inbox.request("c" * 32, {"op": "navigate", "url": "https://example.com/"})
    row = inbox.list()[0]
    assert inbox.decide(row["id"], 0, "decline").state == "declined"
    with pytest.raises(StateMismatchError):
        inbox.decide(row["id"], 1, "approve")


def test_failed_launch_has_terminal_uncertainty():
    inbox = BrowserApprovalInbox()
    inbox.request(SESSION, {"op": "navigate", "url": "https://example.com/"})
    row = inbox.decide(inbox.list()[0]["id"], 0, "approve")
    assert inbox.finish(row, None)["state"] == "indeterminate"
    with pytest.raises(StateMismatchError):
        inbox.decide(row.id, row.revision, "approve")


@pytest.mark.skipif(os.name != "posix", reason="Unix socket gateway")
def test_expired_gateway_rejects_before_receiving_or_connecting():
    from potbot.tools import browser_connect_gateway as module
    from potbot.tools.browser_connect_gateway import BrowserConnectGateway, ConnectPolicy

    gateway = object.__new__(BrowserConnectGateway)
    gateway.deadline = module.time.monotonic() - 1
    responses = []
    gateway.policy = ConnectPolicy(("example.com",))
    gateway._handle(SimpleNamespace(sendall=responses.append))
    assert responses == [b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n"]


@pytest.mark.skipif(os.name != "posix", reason="Private POSIX operator state")
def test_standing_exact_host_persists_and_revokes(tmp_path):
    from uuid import uuid4

    from potbot.tools.browser_approvals import BrowserStandingStore

    workspace, principal = uuid4(), uuid4()
    path = tmp_path / "standing.json"
    tmp_path.chmod(0o700)
    store = BrowserStandingStore(path, workspace, principal)
    inbox = BrowserApprovalInbox(standing=store)
    cmd = {"op": "navigate", "url": "https://accounts.example.com/signin?secret=fixture"}
    assert inbox.request(SESSION, cmd) is None
    row = inbox.list()[0]
    assert inbox.standing() == []
    claimed = inbox.decide(row["id"], row["revision"], "approve_always")
    assert claimed.state == "launching"
    inbox.finish(claimed, "b" * 32)
    assert path.stat().st_mode & 0o777 == 0o600
    assert "secret=fixture" not in path.read_text()
    new = BrowserApprovalInbox(standing=BrowserStandingStore(path, workspace, principal))
    rule = new.standing()[0]
    assert rule["host"] == "accounts.example.com"
    claimed = new.request("c" * 32, cmd)
    assert claimed is not None and claimed.state == "launching"
    assert new.request("c" * 32, cmd) is None  # no duplicate
    assert new.list() == []
    new.finish(claimed, "d" * 32)
    assert new.request("e" * 32, {"op": "navigate", "url": "https://example.com/"}) is None
    assert new.list()[0]["host"] == "example.com"
    assert new.revoke(rule["id"], rule["revision"])["state"] == "revoked"
    with pytest.raises(StateMismatchError):
        new.revoke(rule["id"], rule["revision"])
    next_inbox = BrowserApprovalInbox(standing=store)
    assert next_inbox.request("f" * 32, cmd) is None
    assert next_inbox.list()[0]["state"] == "pending"
    assert next_inbox.standing() == []
    with pytest.raises(ScopeDeniedError):
        BrowserStandingStore(path, uuid4(), principal).read()


@pytest.mark.skipif(os.name != "posix", reason="Private POSIX operator state")
def test_corrupt_standing_never_autoapproves(tmp_path):
    from uuid import uuid4

    from potbot.tools.browser_approvals import BrowserStandingStore

    tmp_path.chmod(0o700)
    path = tmp_path / "standing.json"
    path.write_text("{}")
    path.chmod(0o600)
    store = BrowserStandingStore(path, uuid4(), uuid4())
    inbox = BrowserApprovalInbox(standing=store)
    with pytest.raises(ScopeDeniedError):
        inbox.request(SESSION, {"op": "navigate", "url": "https://example.com/"})
    assert inbox.list()[0]["state"] == "pending"


def test_expired_requests_can_be_explicitly_renewed_but_declined_cannot():
    now = [10.0]
    inbox = BrowserApprovalInbox(lambda: now[0])
    cmd = {"op": "navigate", "url": "https://example.com/"}
    inbox.request(SESSION, cmd)
    old = inbox.list()[0]["id"]
    now[0] += 301
    inbox.request(SESSION, cmd)
    row = inbox.list()[0]
    assert row["id"] != old
    inbox.decide(row["id"], row["revision"], "decline")
    inbox.request(SESSION, cmd)
    assert inbox.list() == []


def test_standing_decision_proof_cannot_be_substituted():
    from uuid import uuid4

    from potbot.tools.browser_approval_proof import sign_browser_approval, verify_browser_approval

    workspace, key, issued = uuid4(), "a" * 43, 100
    proof = sign_browser_approval(key, workspace, SESSION, 0, "approve_always", issued)
    verify_browser_approval(key, workspace, SESSION, 0, "approve_always", issued, proof, now=100)
    for decision in ("approve", "revoke", "decline"):
        with pytest.raises(ScopeDeniedError):
            verify_browser_approval(key, workspace, SESSION, 0, decision, issued, proof, now=100)


@pytest.mark.skipif(os.name != "posix", reason="Private POSIX operator state")
def test_operator_denied_navigation_claims_remembered_launch_once_not_agent(tmp_path, monkeypatch):
    import threading
    from contextlib import nullcontext
    from uuid import uuid4

    from potbot.tools import xpra_app_sessions as mod
    from potbot.tools.browser_approvals import BrowserStandingStore

    tmp_path.chmod(0o700)
    principal = uuid4()
    store = BrowserStandingStore(tmp_path / "standing.json", uuid4(), principal)
    inbox = BrowserApprovalInbox(standing=store)
    cmd = {"op": "navigate", "url": "https://example.com/"}
    inbox.request("b" * 32, cmd)
    item = inbox.list()[0]
    row = inbox.decide(item["id"], item["revision"], "approve_always")
    inbox.finish(row, "c" * 32)
    app = SimpleNamespace(
        recipe=SimpleNamespace(kind="controlled-browser"),
        process=SimpleNamespace(poll=lambda: None),
        indeterminate=False,
        browser_control=SimpleNamespace(
            call=lambda *a, **kw: pytest.fail("navigation was replayed")
        ),
        agent_id=None,
        approved_gateway=None,
        authenticated_transport=None,
    )
    supervisor = object.__new__(mod.XpraApplicationSupervisor)
    supervisor.operator_attachment = None
    supervisor._lock = threading.RLock()
    supervisor._get = lambda identifier: app
    supervisor._guard = SimpleNamespace(fenced=False)
    supervisor.backend = SimpleNamespace(browser_gateway=None)
    supervisor.browser_leases = SimpleNamespace(operation=lambda *a, **kw: nullcontext(None))
    supervisor.principal_id = principal
    supervisor.browser_approvals = inbox
    claims = []

    class Worker:
        def __init__(self, *, target, args, **kwargs):
            assert target == supervisor._auto_launch_browser_approval
            self.row = args[0]

        def start(self):
            claims.append(self.row)

    monkeypatch.setattr(mod.threading, "Thread", Worker)
    for _ in range(2):
        with pytest.raises(ScopeDeniedError):
            supervisor.browser_command(SESSION, cmd, lease_token="fixture")
    assert len(claims) == 1 and claims[0].state == "launching"
    assert inbox.list() == []
    app.agent_id = uuid4()
    with pytest.raises(ScopeDeniedError):
        supervisor.browser_command(
            "d" * 32, cmd, actor_agent_id=app.agent_id, lease_token="fixture"
        )
    assert len(claims) == 1 and inbox.list() == []
