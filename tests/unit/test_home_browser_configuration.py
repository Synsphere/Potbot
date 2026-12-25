"""Portable Home API configuration and local disclosure gate (no X11 imports)."""

from __future__ import annotations

import hashlib
import json
import time
from uuid import uuid4

import pytest

from potbot.controller.home_browser_evidence import HomeBrowserGrant, HomeBrowserGrantLoader
from potbot.controller.reasoning_investigation import EvidenceGateway, ReasoningInvestigator
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import CapabilityUnavailableError, ScopeDeniedError


def test_home_browser_grant_scope_and_expiry(tmp_path):
    actor = WorkspaceContext(uuid4(), uuid4())
    text = "Verify public page"
    doc = {
        "schema": "potbot-home-browser-grant/v1",
        "grant_id": str(uuid4()),
        "workspace_id": str(actor.workspace_id),
        "principal_id": str(actor.principal_id),
        "agent_id": str(uuid4()),
        "session_id": "a" * 32,
        "lease_token": "t" * 48,
        "snapshot_id": str(uuid4()),
        "repository_state_id": str(uuid4()),
        "task_revision_id": str(uuid4()),
        "task_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "expected_display_url": "https://example.com/",
        "expected_title": "Example Domain",
        "expires_unix": int(time.time()) + 60,
        "navigation_receipt_sha256": "b" * 64,
    }
    grant = HomeBrowserGrant.parse(json.dumps(doc), actor)
    assert grant.expected_title == "Example Domain" and "t" * 48 not in repr(grant)
    for update in (
        {"workspace_id": str(uuid4())},
        {"expires_unix": int(time.time()) + 1000},
        {"expected_display_url": "https://127.0.0.1/"},
        {"lease_token": "short"},
    ):
        with pytest.raises(ScopeDeniedError):
            HomeBrowserGrant.parse(json.dumps({**doc, **update}), actor)
    loader = HomeBrowserGrantLoader(
        path=tmp_path / "private" / "grant.json",
        actor=actor,
        database=None,
        artifacts=None,
        reasoning_root=tmp_path,
        service_token="x" * 48,
    )
    assert loader(actor, uuid4().hex, text).available() == ()


def test_granted_browser_graph_must_not_send_external_model_calls(tmp_path):
    actor = WorkspaceContext(uuid4(), uuid4())
    engine = ReasoningInvestigator(
        root=tmp_path, gateway_factory=lambda *_: EvidenceGateway(local_only=True)
    )
    with pytest.raises(CapabilityUnavailableError, match="qualified local"):
        engine.run(
            context=actor,
            run_id=uuid4().hex,
            task="public title",
            system="",
            models=[{"provider": "openai", "model": "external"}],
            options={"max_output_tokens": 128},
            invoke=lambda *_: pytest.fail("external inference must not dispatch"),
            on_text=lambda _: None,
            emit=lambda *a, **k: None,
        )
