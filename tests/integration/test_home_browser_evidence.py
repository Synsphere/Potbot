# ruff: noqa: E402
"""Real graph + sealed ACT/OBSERVE Cogs + PostgreSQL + private HTTP bridge.

Only the Chromium process and allocation syscall boundary are scripted.
"""

from __future__ import annotations

import hashlib
import json
import sys
import traceback
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest

if sys.platform != "linux":
    pytest.skip(
        "Xpra operator fixture requires Linux; Home client tests remain portable",
        allow_module_level=True,
    )
from fastapi import FastAPI
from fastapi.testclient import TestClient
from potbot.api.ui_home_browser import register_home_browser_setup
from potbot.cogs.registry import BoundCogRegistry
from potbot.controller.home_browser_evidence import QUERY, HomeBrowserGrantLoader
from potbot.controller.reasoning_investigation import ReasoningInvestigator
from potbot.controller.reasoning_runtime import PostgresReasoningStore, PostgresSteeringInbox
from potbot.controller.reasoning_tree import ReasoningTree
from potbot.domain.errors import ScopeDeniedError
from potbot.domain.model_specialization import NODE_SPECIALIZATION
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.providers.contracts import OLLAMA_CPU_PROVIDER
from potbot.semantics.service import SynService
from potbot.tools.browser_session_leases import BrowserSessionCoordinator
from potbot.tools.x11_workspace_server import WorkspaceXServer, create_app
from tests.integration.test_repository_states import setup
from tests.unit.test_home_browser_bridge import TITLE, TOKEN, URL, fixture
from tests.unit.test_reasoning_investigation_r4 import _critique_for

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize("hosted", [False, True])
def test_operator_setup_to_home_graph_retains_cog_receipts(app_env, tmp_path, monkeypatch, hosted):
    _, artifacts, _, _, state, _ = setup(app_env, tmp_path)
    host, app, agent, _, _, _, touches = fixture(tmp_path)
    actor = app_env.context
    host.workspace_id, host.principal_id = actor.workspace_id, actor.principal_id
    host.browser_leases = BrowserSessionCoordinator(actor.workspace_id, actor.principal_id)
    host.start = lambda kind, agent_id: {"id": app.id, "state": "running"}
    setup_token = "s" * 48

    def authorize(value):
        if value != setup_token:
            raise ScopeDeniedError("operator setup denied")

    xpra = TestClient(
        create_app(
            WorkspaceXServer(actor.workspace_id, tmp_path, readonly_mode=True),
            TOKEN,
            "http://localhost:3100",
            host,
            home_browser_authorize=authorize,
        )
    )

    responses = []

    def send(url, **kw):
        path = urlsplit(url).path
        response = xpra.post(path, json=kw["json"], headers=kw["headers"])
        responses.append((path, response.status_code))
        return response

    monkeypatch.setattr(httpx, "post", send)
    registry = BoundCogRegistry.browser()
    sealed = SynService(app_env.db, artifacts).import_snapshot(
        actor, app_env.repository_id, "home-browser-test", registry.snapshot
    )
    task = "Verify the approved page title"
    model_name = "gemini-fixture"
    roles = ("reasoning", "research", "evaluation", "synthesis")
    policy = HostedPolicy(
        False, (RateRule("gemini", model_name, 0, 0, roles, "gemini"),), 16384, 256, 90, 0
    )
    loader = HomeBrowserGrantLoader(
        path=tmp_path / "private" / "grant.json",
        actor=actor,
        database=app_env.db,
        artifacts=artifacts,
        reasoning_root=tmp_path,
        service_token=TOKEN,
        public_test_policy=policy if hosted else None,
    )
    assert loader(actor, uuid4().hex, task).available() == ()
    api = FastAPI()
    register_home_browser_setup(api, loader, lambda _: actor, authorize, ("http://localhost:3100",))
    client = TestClient(api)
    command = {
        "confirm": True,
        "grant_id": str(uuid4()),
        "agent_id": str(agent),
        "snapshot_id": sealed["scope"]["snapshot_id"],
        "repository_state_id": str(state["id"]),
        "task_revision_id": str(uuid4()),
        "task_sha256": hashlib.sha256(task.encode()).hexdigest(),
        "expected_display_url": URL,
        "expected_title": TITLE,
    }
    if hosted:
        command["public_test_scope"] = {
            "schema": "potbot-public-home-test/v1",
            "purpose": "browser_public_observation",
            "confirm_public_synthetic": True,
            "io_profile": "raw-v1",
            "policy_sha256": policy.fingerprint,
            "max_invocations": 12,
            "max_output_tokens": 256,
            "routes": [
                {
                    "provider": "gemini",
                    "model": model_name,
                    "specialization": role,
                    "difficulty": "complex",
                    "profile_sha256": "b" * 64,
                    "connection_sha256": "c" * 64,
                    "protocol": "gemini",
                    "response_format": "text" if role == "synthesis" else "json_object",
                }
                for role in roles
            ],
        }
    headers = {
        "Origin": "http://localhost:3100",
        "Authorization": "Bearer " + TOKEN,
        "X-Potbot-Expected-Principal": str(actor.principal_id),
    }
    with pytest.raises(ScopeDeniedError):
        client.post("/v1/ui/home-browser/prepare", json=command, headers=headers)
    headers["X-Potbot-Setup-Token"] = setup_token
    try:
        response = client.post("/v1/ui/home-browser/prepare", json=command, headers=headers)
    except Exception as error:
        # The public boundary deliberately suppresses underlying detail. Reveal
        # only exception type and source location in this synthetic test, not
        # messages, response bodies, tokens, or any production authorization.
        chain = []
        seen = set()
        current = error
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            frames = traceback.extract_tb(current.__traceback__)
            location = f"{frames[-1].name}:{frames[-1].lineno}" if frames else "unknown"
            chain.append((type(current).__name__, location))
            current = current.__cause__ or current.__context__
        pytest.fail(f"Synthetic browser setup chain={chain}; HTTP statuses={responses}")
    assert response.status_code == 200
    prepared = response.json()
    assert set(prepared) == {"status", "grant_id", "expires_unix", "navigation_receipt_sha256"}
    assert prepared["status"] == "granted" and touches == [{"op": "navigate", "url": URL}]
    assert loader(actor, uuid4().hex, "wrong task").available() == ()
    store = PostgresReasoningStore(app_env.db)
    engine = ReasoningInvestigator(
        root=tmp_path,
        state_store=store,
        steering_inbox=PostgresSteeringInbox(app_env.db),
        gateway_factory=loader,
        policy=policy if hosted else None,
    )
    selected = []

    def model(model, system, prompt, options, on_text, run_id, cancelled):
        selected.append(model["provider"])
        if hosted:
            assert model["model"] == model_name and "PRIVATE account data" not in prompt
            assert "artifact:" not in prompt
        if "'hypotheses'" in system:
            output = json.dumps(
                {
                    "hypotheses": [
                        {
                            "hypothesis": "Observe browser",
                            "assumptions": [],
                            "questions": [{"channel": "external_tools", "query": QUERY}],
                        }
                    ]
                }
            )
        elif "'evaluations'" in system:
            assert TITLE in prompt and "PRIVATE account data" not in prompt
            output = _critique_for(prompt)
        else:
            assert TITLE in prompt and "PRIVATE account data" not in prompt
            output = TITLE
        on_text(output)
        return output, {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}, "stop"

    def hosted_route(role, _payload):
        specialization = NODE_SPECIALIZATION[role]
        return [
            {
                "provider": "gemini",
                "model": model_name,
                "protocol": "gemini",
                "roles": [specialization],
                "_benchmark_connection": "c" * 64,
                "_qualified_hosted_route": {
                    "specialization": specialization,
                    "difficulty": "complex",
                    "profile_sha256": "b" * 64,
                },
            }
        ]

    run_id = uuid4().hex
    result = engine.run(
        context=actor,
        run_id=run_id,
        task=task,
        system="" if hosted else "Observe only",
        models=hosted_route("hypothesis_generator", {})
        if hosted
        else [
            {"provider": OLLAMA_CPU_PROVIDER, "model": "fixture"},
            {"provider": "openai", "model": "denied"},
        ],
        options={
            "max_output_tokens": 256,
            **({"potbot_public_test_grant": command["grant_id"]} if hosted else {}),
        },
        route_node=hosted_route if hosted else None,
        invoke=model,
        on_text=lambda _: None,
        emit=lambda *a, **k: None,
    )
    assert result.text == TITLE and result.evidence_status == "executed"
    assert touches == [{"op": "navigate", "url": URL}, {"op": "state"}]
    assert set(selected) == ({"gemini"} if hosted else {OLLAMA_CPU_PROVIDER})
    assert not policy.allow_prompt_disclosure
    tree = ReasoningTree.load(result.tree_path)
    assert any(node.evidence for node in tree.nodes.values())
    assert loader(actor, uuid4().hex, task).available() == ()
    assert store.inspect(actor, run_id)["state"] == "completed"
    with app_env.db.transaction(actor) as conn:
        rows = conn.execute(
            "SELECT c.scope->>'cog_ref' AS cog,e.stage FROM execution_run_contracts c "
            "JOIN LATERAL (SELECT stage FROM syn_execution_events WHERE workspace_id=c.workspace_id "
            "AND run_id=c.run_id ORDER BY sequence DESC LIMIT 1) e ON true "
            "WHERE c.workspace_id=%s AND c.scope->>'kind'='browser'",
            (actor.workspace_id,),
        ).fetchall()
    assert {(row["cog"], row["stage"]) for row in rows} == {
        ("syn://cog/potbot-browser-act-v1", "completed"),
        ("syn://cog/potbot-browser-observe-v1", "completed"),
    }
