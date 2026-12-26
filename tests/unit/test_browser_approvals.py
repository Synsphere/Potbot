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
