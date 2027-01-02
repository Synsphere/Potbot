"""Synthetic public sources. No HTTP, credentials, provider generation or private source data."""

from __future__ import annotations

import copy
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from potbot.api.openai_compat import OpenAICompatibility, parse_chat
from potbot.controller import public_home_test_dispatch
from potbot.controller.public_home_research import (
    QUERY,
    PublicResearchGrant,
    PublicResearchGrantLoader,
)
from potbot.controller.public_home_test_dispatch import ScopedPublicHomeDispatcher
from potbot.controller.reasoning_investigation import ReasoningInvestigator
from potbot.domain.errors import InvalidInputError, ScopeDeniedError, StateMismatchError
from potbot.domain.model_specialization import NODE_SPECIALIZATION
from potbot.domain.research_evidence import build_citation
from potbot.domain.serialization import content_hash
from potbot.research.contracts import ResearchScope
from potbot.research.extraction import extract_document
from tests.unit.test_public_home_test_scope import MODEL, fixture, route
from tests.unit.test_reasoning_investigation_r4 import _critique_for


def research_fixture():
    actor, grant, policy, raw_scope, scope = fixture()
    options = parse_chat(
        {
            "model": "potbot",
            "messages": [{"role": "user", "content": "What is the documented sample threshold?"}],
            "potbot_public_test_grant": str(grant),
            "max_tokens": 256,
        }
    )
    quote = "The documented sample threshold is 42."
    raw = (quote + "\nPRIVATE NOT APPROVED.").encode()
    extraction = extract_document(raw, "text/plain")
    source = {
        "id": "a" * 64,
        "sourceId": "a" * 64,
        "requestedUrl": "https://example.com/guide",
        "resolvedUrl": "https://example.com/guide",
        "retrievedAt": "2027-01-02T00:00:00+00:00",
        "rawSha256": hashlib.sha256(raw).hexdigest(),
    }
    spec = {
        "runId": str(uuid4()),
        "sourceId": "a" * 64,
        "startByte": 0,
        "endByte": len(quote.encode()),
        "quoteSha256": hashlib.sha256(quote.encode()).hexdigest(),
    }
    research_scope = ResearchScope(actor.workspace_id, *(uuid4() for _ in range(5)), "b" * 64)
    citation = build_citation(
        spec,
        source,
        extraction,
        research_scope=research_scope,
        receipt_sha256="c" * 64,
        freshness_seconds=0,
    )

    class Workbench:
        calls = 0
        edited = False

        def citation(self, scope, value):
            self.calls += 1
            assert scope == actor and value == spec
            selected = copy.deepcopy(citation)
            if self.edited:
                selected["quote"] = "tampered"
            return {
                "scope": {
                    "workspaceId": str(actor.workspace_id),
                    "principalId": str(actor.principal_id),
                },
                "citation": selected,
            }

    refs = [
        {
            "alias": "S1",
            "spec": spec,
            "url": source["requestedUrl"],
            "raw_sha256": citation["rawSha256"],
            "receipt_sha256": citation["receiptSha256"],
            "citation_sha256": citation["sha256"],
        }
    ]
    raw_scope = {
        **raw_scope,
        "purpose": "research_public_citations",
        "citation_grants_sha256": content_hash(refs),
    }
    doc = {
        "schema": "potbot-public-home-research-grant/v1",
        "confirm": True,
        "grant_id": str(grant),
        "task_sha256": hashlib.sha256(options["prompt"].encode()).hexdigest(),
        "expires_unix": scope.expires_unix,
        "workspace_id": str(actor.workspace_id),
        "principal_id": str(actor.principal_id),
        "route_scope": raw_scope,
        "citations": refs,
    }
    return actor, policy, options, doc, Workbench(), quote


def setup_grant(tmp_path):
    actor, policy, options, doc, workbench, quote = research_fixture()
    loader = PublicResearchGrantLoader(
        tmp_path / "private" / "grant.json", actor, policy, workbench
    )

    def auth(token):
        if token != "synthetic-setup":
            raise ScopeDeniedError("setup required")

    with pytest.raises(ScopeDeniedError):
        loader.prepare(actor, doc, "wrong", auth)
    assert not loader.path.exists()
    assert loader.prepare(actor, doc, "synthetic-setup", auth)["status"] == "granted"
    assert workbench.calls == 1
    return actor, policy, options, doc, workbench, quote, loader


def test_research_projection_only_reviewed_literal_and_exact_receipt(tmp_path):
    actor, _, options, doc, workbench, quote, loader = setup_grant(tmp_path)
    run = uuid4().hex
    gateway = loader(actor, run, options["prompt"])
    assert gateway.public_test_claim()
    assert not gateway.public_test_claim()
    assert gateway.search(channel="external_libraries", query="unapproved", run_id=run) == ()
    result = gateway.search(channel="external_libraries", query=QUERY, run_id=run)
    assert len(result) == 1 and result[0].source_ref == "public-research:S1"
    projected = json.loads(result[0].excerpt)
    assert projected["quote"] == quote and projected["public_url"] == "https://example.com/guide"
    assert "PRIVATE" not in result[0].excerpt
    assert str(doc["citations"][0]["spec"]["runId"]) not in result[0].excerpt
    assert result[0].receipt_ref == "sha256:" + "c" * 64
    assert workbench.calls == 2
    assert gateway.search(channel="external_libraries", query=QUERY, run_id=run) == ()
    assert gateway.public_test_finalize("It is 42. [S1]").endswith("[S1] https://example.com/guide")
    for bad in (
        "It is 42.",
        "It is 42. [S2]",
        "It is 42. [S99]",
        "It is 42. [S1] https://bad.example.com/",
    ):
        with pytest.raises(StateMismatchError):
            gateway.public_test_finalize(bad)
    assert not loader(actor, uuid4().hex, options["prompt"]).available()


def test_tampered_stale_private_grants_denied(tmp_path):
    actor, policy, options, doc, workbench, _, loader = setup_grant(tmp_path)
    for update in (
        {"workspace_id": str(uuid4())},
        {"principal_id": str(uuid4())},
        {"expires_unix": 1},
        {"confirm": False},
    ):
        with pytest.raises((ScopeDeniedError, InvalidInputError)):
            PublicResearchGrant.parse({**doc, **update}, actor)
    for bad_url in (
        "https://127.0.0.1/secret",
        "https://example.com/guide?token=private",
        "https://example.internal/private",
    ):
        refs = copy.deepcopy(doc["citations"])
        refs[0]["url"] = bad_url
        raw = {
            **doc,
            "citations": refs,
            "route_scope": {**doc["route_scope"], "citation_grants_sha256": content_hash(refs)},
        }
        with pytest.raises((ScopeDeniedError, InvalidInputError)):
            PublicResearchGrant.parse(raw, actor)
    assert not loader(actor, uuid4().hex, "private unrelated context").available()
    run = uuid4().hex
    gateway = loader(actor, run, options["prompt"])
    assert gateway.public_test_claim()
    workbench.edited = True
    with pytest.raises(ScopeDeniedError):
        gateway.search(channel="external_libraries", query=QUERY, run_id=run)
    with pytest.raises(StateMismatchError):
        gateway.public_test_finalize("42 [S1]")


@pytest.mark.parametrize(
    "answer,valid", [("The threshold is 42. [S1]", True), ("The threshold is 42. [S2]", False)]
)
def test_real_home_graph_research_citation_finalization(monkeypatch, tmp_path, answer, valid):
    actor, policy, options, doc, workbench, quote, loader = setup_grant(tmp_path)
    graph = ReasoningInvestigator(root=tmp_path / "reasoning", policy=policy)
    automatic = SimpleNamespace(
        directory=SimpleNamespace(policy=policy, database=object(), credentials=object()),
        evidence=object(),
        policy_path=tmp_path / "providers.json",
        _current=lambda: True,
    )
    output = []
    calls = []

    class Directory:
        def __init__(self, db, p, credentials):
            assert p.allow_prompt_disclosure and not policy.allow_prompt_disclosure
            self.catalog = lambda actor: pytest.fail("ordinary discovery")
            self.credentials = credentials

    class Selector:
        def __init__(self, *args, **kwargs):
            pass

        def refresh(self):
            pass

        def select(self, role, query):
            return [route(NODE_SPECIALIZATION[role])]

    class Transport:
        def __init__(self, *args, **kwargs):
            assert kwargs["defer_interactive_publication"] is True

        def _invoke(self, candidate, system, prompt, opt, emit, run_id, cancelled):
            calls.append(candidate["roles"][0])
            assert candidate["model"] == MODEL and "PRIVATE NOT APPROVED" not in prompt
            if "'hypotheses'" in system:
                value = json.dumps(
                    {
                        "hypotheses": [
                            {
                                "hypothesis": "Use exact public citation",
                                "assumptions": [],
                                "questions": [{"channel": "external_libraries", "query": QUERY}],
                            }
                        ]
                    }
                )
            elif "'evaluations'" in system:
                assert quote in prompt
                value = _critique_for(prompt)
            else:
                assert quote in prompt
                value = answer
            emit(value)
            return value, {"prompt_tokens": 25, "completion_tokens": 15, "total_tokens": 40}, "stop"

    monkeypatch.setattr(public_home_test_dispatch, "HostedModelDirectory", Directory)
    monkeypatch.setattr(public_home_test_dispatch, "ScopedPublicHomeRoutes", Selector)
    monkeypatch.setattr(public_home_test_dispatch, "OpenAICompatibility", Transport)
    dispatcher = ScopedPublicHomeDispatcher(
        automatic,
        graph,
        SimpleNamespace(emit=lambda *a, **k: None),
        research_gateway_factory=loader,
    )

    def denied(*a, **k):
        pytest.fail("ordinary route must not run")

    api = OpenAICompatibility(denied, policy, object(), public_home_dispatch=dispatcher)
    api.preflight(actor, options)
    if valid:
        res = api.stream(actor, options, output.append, uuid4().hex)
        assert res.text.endswith("[S1] https://example.com/guide")
        assert output == [res.text] and res.invocations == 4
    else:
        with pytest.raises((InvalidInputError, StateMismatchError, ScopeDeniedError)):
            api.stream(actor, options, output.append, uuid4().hex)
        assert output == []
    assert len(calls) == 4 and not policy.allow_prompt_disclosure


def test_operator_research_grant_http_requires_setup_and_exact_scope(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from potbot.api.ui_research import register_research_routes

    actor, policy, options, doc, workbench, _ = research_fixture()
    loader = PublicResearchGrantLoader(
        tmp_path / "private" / "grant.json", actor, policy, workbench
    )
    app = FastAPI()
    origin = "http://localhost:3100"

    def auth(value):
        if value != "Bearer synthetic-api":
            raise ScopeDeniedError("authentication required")
        return actor

    def authorize(value):
        if value != "synthetic-setup":
            raise ScopeDeniedError("operator setup required")

    register_research_routes(
        app,
        object(),
        auth,
        (origin,),
        actor.workspace_id,
        authorize,
        service=workbench,
        home_research_loader=loader,
    )
    client = TestClient(app)
    headers = {
        "Authorization": "Bearer synthetic-api",
        "Origin": origin,
        "X-Potbot-Expected-Principal": str(actor.principal_id),
        "Idempotency-Key": "synthetic-research",
    }
    with pytest.raises(ScopeDeniedError):
        client.post("/v1/ui/research/home-grants", json=doc, headers=headers)
    assert not loader.path.exists()
    headers["X-Potbot-Setup-Token"] = "synthetic-setup"
    response = client.post("/v1/ui/research/home-grants", json=doc, headers=headers)
    assert response.status_code == 200
    assert response.json() == {
        "status": "granted",
        "grant_id": doc["grant_id"],
        "expires_unix": doc["expires_unix"],
    }
    assert "quote" not in response.text and workbench.calls == 1


@pytest.mark.parametrize("fault", ["stale", "unknown-publication", "redirect", "foreign-workspace"])
def test_research_projection_even_rehashed_wrong_source_or_stale_evidence_denied(fault):
    actor, _, options, doc, workbench, _ = research_fixture()
    spec = doc["citations"][0]["spec"]
    envelope = workbench.citation(actor, spec)
    cited = envelope["citation"]
    if fault == "stale":
        cited["freshnessSeconds"] = 60
        cited["publishedAt"] = "2020-01-01T00:00:00+00:00"
        cited["publicationProvenance"] = "source_reported"
    elif fault == "unknown-publication":
        cited["freshnessSeconds"] = 60
        cited["publishedAt"] = None
        cited["publicationProvenance"] = None
    elif fault == "redirect":
        cited["resolvedUrl"] = "https://unapproved.example.com/guide"
    else:
        cited["researchScope"]["workspace_id"] = str(uuid4())
    cited["sha256"] = content_hash({key: value for key, value in cited.items() if key != "sha256"})
    refs = copy.deepcopy(doc["citations"])
    refs[0]["citation_sha256"] = cited["sha256"]
    altered = {
        **doc,
        "citations": refs,
        "route_scope": {**doc["route_scope"], "citation_grants_sha256": content_hash(refs)},
    }
    grant = PublicResearchGrant.parse(altered, actor)
    with pytest.raises(ScopeDeniedError):
        grant.project(SimpleNamespace(citation=lambda *a: envelope))
