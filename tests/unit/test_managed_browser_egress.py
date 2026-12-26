"""Managed browser network policy: default deny, exact host, no secret transport."""

import json
from uuid import uuid4

import pytest

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.tools import managed_browser_egress as module
from potbot.tools.connect_policy import ConnectPolicy


@pytest.fixture
def selection():
    workspace = uuid4()
    return workspace, {
        "profile": "potbot.browser-readonly-egress/1",
        "workspace_id": str(workspace),
        "hosts": ["distrokid.com", "search.google.com", "accounts.google.com"],
    }


def test_absence_leaves_managed_runtime_offline(tmp_path, monkeypatch, selection):
    monkeypatch.setattr(module, "_SELECTION_ROOT", tmp_path)
    assert module.managed_browser_egress(selection[0]) == {}


def test_valid_exact_scope(selection):
    workspace, source = selection
    result = module.parse_readonly_selection(json.dumps(source).encode(), workspace)
    assert result.hosts == tuple(source["hosts"])


@pytest.mark.parametrize(
    "change",
    [
        {"profile": "potbot.browser-authenticated-egress/1"},
        {"workspace_id": str(uuid4())},
        {"hosts": ["*.google.com"]},
        {"hosts": ["127.0.0.1"]},
        {"hosts": ["example.com", "example.com"]},
        {"hosts": []},
        {"hosts": "example.com"},
        {"hosts": ["example.com:443"]},
        {"cookies": True},
    ],
)
def test_selection_denies_widened_or_foreign_authority(selection, change):
    workspace, source = selection
    with pytest.raises((ScopeDeniedError, InvalidInputError)):
        module.parse_readonly_selection(json.dumps({**source, **change}).encode(), workspace)


@pytest.mark.parametrize("url", ["https://distrokid.com/signin/", "http://distrokid.com/signin/"])
def test_offline_navigation_definitely_rejected_before_dispatch(url):
    with pytest.raises(ScopeDeniedError, match="not configured"):
        module.require_navigation_egress({"op": "navigate", "url": url}, None)


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/",
        "http://distrokid.com/",
        "https://distrokid.com:444/",
        "https://user@distrokid.com/",
        "https://distrokid.com.evil.example/",
    ],
)
def test_no_network_fallback_or_alias(url):
    with pytest.raises(ScopeDeniedError):
        module.require_navigation_egress(
            {"op": "navigate", "url": url}, ConnectPolicy(("distrokid.com",))
        )


def test_local_and_exact_https_navigation_allowed_to_normal_validator():
    for url in ("file:///home/example.html", "about:blank"):
        module.require_navigation_egress({"op": "navigate", "url": url}, None)
    module.require_navigation_egress(
        {"op": "navigate", "url": "https://distrokid.com/signin/"},
        ConnectPolicy(("distrokid.com",)),
    )
    module.require_navigation_egress({"op": "state"}, None)
