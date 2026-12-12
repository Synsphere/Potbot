"""One mock service covers credential setup, discovery, routing and benchmark export."""

from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from potbot.api.openai_compat import OpenAICompatibility, parse_chat
from potbot.api.ui_api_setup import register_api_setup_routes
from potbot.credentials import CredentialStore
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.evaluation.agentic_model_bench import ModelTarget
from potbot.evaluation.agentic_model_transport import BenchmarkTransport
from potbot.evaluation.hosted_benchmark_roster import (
    benchmark_roster,
    verify_benchmark_roster_policy,
)
from potbot.models.compatible_services import CompatibleService, compatible_api_root
from potbot.models.hosted_catalog import HostedModelDirectory
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.providers import (
    HostedProviderClient,
    ProviderAPIError,
    ProviderRequest,
    ProviderSelection,
)
from potbot.service_credentials import ServiceCredentials

SERVICE = "compatible-team"
ROOT = "https://models.example.test/gateway/v1"
MODEL = "vendor/account-model"
KEY = "test-credential-without-real-access"
SETUP = "fixture-setup-" + "s" * 40
ORIGIN = "http://127.0.0.1:3100"


class Vault:
    def __init__(self):
        self.values = {}

    def get_password(self, service, username):
        return self.values.get((service, username))

    def set_password(self, service, username, value):
        self.values[service, username] = value

    def delete_password(self, service, username):
        del self.values[service, username]


@pytest.mark.parametrize(
    "bad",
    [
        "http://models.example.test/v1",
        "https://name:pass@models.example.test/v1",
        "https://models.example.test/v1?key=hidden",
        "https://models.example.test/v1#x",
        "https://models.example.test/v1/../other",
        "https://models.example.test/%2fother",
        "https://models.example.test\\other",
        "https://models.example.test:0/v1",
        "ftp://models.example.test/v1",
        "https://models.example.test/v1\n",
    ],
)
def test_api_root_denies_unsafe_or_ambiguous_values(bad):
    with pytest.raises(InvalidInputError):
        compatible_api_root(bad)


def test_policy_requires_registered_service_and_exact_rules():
    assert compatible_api_root("http://[::1]:8000/v1/") == "http://[::1]:8000/v1"
    with pytest.raises(InvalidInputError):
        RateRule(SERVICE, "*", 100, 200)
    with pytest.raises(InvalidInputError):
        HostedPolicy(rules=(RateRule(SERVICE, MODEL, 100, 200),))
    initial = HostedPolicy()
    assert "compatible_services" not in initial.to_dict()
    policy = replace(initial, compatible_services=(CompatibleService(SERVICE, ROOT + "/"),))
    assert HostedPolicy.from_dict(policy.to_dict()) == policy
    assert initial.fingerprint != policy.fingerprint


def test_setup_discovery_feeds_reasoning_inference_and_benchmark(monkeypatch, tmp_path, capsys):
    from scripts.benchmark_agentic_models import main

    context = WorkspaceContext(uuid4(), uuid4())

    class Database:
        @contextmanager
        def transaction(self, actor):
            assert actor == context
            yield None

    calls = []
    available = [True]

    def upstream(request):
        calls.append((request.method, request.url.path))
        assert request.url.host == "models.example.test"
        assert request.headers["authorization"] == "Bearer " + KEY
        if request.method == "GET":
            assert request.url.path == "/gateway/v1/models" and not request.content
            if not available[0]:
                return httpx.Response(200, json={"data": []})
            if not request.url.query:
                return httpx.Response(
                    200, json={"data": [{"id": MODEL}], "has_more": True, "last_id": MODEL}
                )
            assert request.url.params["after_id"] == MODEL
            return httpx.Response(
                200, json={"data": [{"id": "unapproved"}, {"id": "media", "type": "video"}]}
            )
        assert request.method == "POST" and request.url.path == "/gateway/v1/chat/completions"
        body = json.loads(request.content)
        assert body["model"] == MODEL and body["stream"] is False
        assert "max_tokens" not in body and "stream_options" not in body
        assert body["max_completion_tokens"] in (32, 384)
        return httpx.Response(
            200,
            json={
                "model": MODEL,
                "choices": [{"message": {"content": "An answer"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
            },
        )

    with httpx.Client(transport=httpx.MockTransport(upstream)) as transport:

        def client_factory(resolver, **options):
            return HostedProviderClient(resolver, http_client=transport, **options)

        monkeypatch.setattr("potbot.models.hosted_catalog.HostedProviderClient", client_factory)
        credentials = ServiceCredentials(environment={}, store=CredentialStore(backend=Vault()))
        credentials.store.set("api.setup_token", SETUP)
        endpoint = CompatibleService(SERVICE, ROOT, "max_completion_tokens")
        rate = RateRule(SERVICE, MODEL, 500, 600, ("reasoning",))
        policy = HostedPolicy(True, (rate,), compatible_services=(endpoint,))
        directory = HostedModelDirectory(Database(), policy, credentials)
        app = FastAPI()
        register_api_setup_routes(
            app,
            directory.database,
            lambda _: context,
            (ORIGIN,),
            credentials,
            discover=directory.discover,
            changed=directory.invalidate_provider,
            compatible_services=(endpoint,),
        )
        compat = OpenAICompatibility(
            directory.catalog, policy, credentials, client_factory=client_factory
        )
        headers = {"origin": ORIGIN, "x-potbot-setup-token": SETUP}
        path = "/v1/ui/setup/apis/" + SERVICE
        with TestClient(app) as api:
            saved = api.put(
                path, json={"confirm": True, "key": KEY, "replace": False}, headers=headers
            )
            assert saved.status_code == 200 and KEY not in saved.text and not calls
            identifier = f"{SERVICE}/{MODEL}"
            assert not any(row["id"] == identifier for row in compat.models(context)["data"])
            response = api.post(path + "/test", json={"confirm": True}, headers=headers)
            assert response.json() == {
                "id": SERVICE,
                "verified": True,
                "status": "reachable",
                "modelCount": 3,
                "catalogUpdated": True,
            }
            assert ROOT not in response.text and KEY not in response.text
            listing = directory.catalog(context)
            assert len(calls) == 2 and all(method == "GET" for method, _ in calls)
            rows = {row["model"]: row for row in listing["models"]}
            assert rows[MODEL]["source"] == "provider_catalog" and rows[MODEL]["generation_enabled"]
            assert rows[MODEL]["capability_verification_required"] and not rows[MODEL]["qualified"]
            assert (
                not rows["unapproved"]["generation_enabled"]
                and not rows["media"]["generation_enabled"]
            )
            assert identifier in {row["id"] for row in compat.models(context)["data"]}
            assert [row["model"] for row in compat._route(context, "potbot")] == [MODEL]
            envelope = {"schema_version": 1, "data": listing, "error": None}
            roster = benchmark_roster(envelope, [identifier], policy)
            snapshot_path, policy_path = tmp_path / "roster.json", tmp_path / "policy.json"
            snapshot_path.write_text(json.dumps(envelope), encoding="utf-8")
            policy_path.write_text(json.dumps(policy.to_dict()), encoding="utf-8")
            assert (
                main(
                    [
                        "export-hosted-models",
                        "--catalog",
                        str(snapshot_path),
                        "--provider-policy",
                        str(policy_path),
                        "--model",
                        identifier,
                    ]
                )
                == 0
            )
            assert json.loads(capsys.readouterr().out) == roster
            target = ModelTarget.from_dict(roster["models"][0])
            assert (
                target.model == MODEL
                and "coding" not in target.roles
                and "planning" in target.roles
            )
            assert ROOT not in json.dumps(roster) and KEY not in json.dumps(roster)
            with pytest.raises(InvalidInputError):
                benchmark_roster(envelope, [f"{SERVICE}/unapproved"], policy)
            with pytest.raises(InvalidInputError):
                verify_benchmark_roster_policy(
                    [target],
                    replace(
                        policy,
                        compatible_services=(
                            CompatibleService(SERVICE, "https://alternate.example.test/v1"),
                        ),
                    ),
                )
            output = compat.stream(
                context,
                parse_chat(
                    {
                        "model": identifier,
                        "messages": [{"role": "user", "content": "test"}],
                        "max_tokens": 32,
                    }
                ),
                lambda _: None,
                uuid4().hex,
            )
            assert output.text == "An answer" and output.usage["total_tokens"] == 10
            benchmark = BenchmarkTransport(
                policy=policy, credentials=credentials, client_factory=client_factory
            )
            generation = benchmark.request(target, SimpleNamespace(user="test", system=""))
            assert generation.returned_model == MODEL and generation.output_tokens == 3
            available[0] = False
            assert (
                api.post(path + "/test", json={"confirm": True}, headers=headers).json()[
                    "modelCount"
                ]
                == 0
            )
            assert not any(row["id"] == identifier for row in compat.models(context)["data"])
            assert (
                api.request("DELETE", path, json={"confirm": True}, headers=headers).status_code
                == 200
            )
            assert not any(row["id"] == identifier for row in compat.models(context)["data"])


def test_unregistered_compatible_provider_never_resolves_a_key():
    client = HostedProviderClient(
        lambda _: pytest.fail("credentials checked before endpoint registration")
    )
    try:
        with pytest.raises(ScopeDeniedError):
            client.list_models(SERVICE)
    finally:
        client.close()


def test_compatible_provider_does_not_follow_redirects_or_expose_reflected_credentials():
    policy = HostedPolicy(
        True,
        (RateRule(SERVICE, MODEL, 500, 600),),
        compatible_services=(CompatibleService(SERVICE, ROOT),),
    )
    calls = []

    def upstream(request):
        calls.append(request.method)
        assert request.url.host == "models.example.test"
        if request.method == "GET":
            return httpx.Response(
                302, headers={"Location": "https://different.example.test/models"}
            )
        return httpx.Response(
            200,
            json={
                "model": MODEL,
                "choices": [{"message": {"content": KEY}, "finish_reason": "stop"}],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(upstream)) as transport:
        client = HostedProviderClient(
            lambda _: KEY,
            http_client=transport,
            authorize=policy.authorize,
            **policy.transport_options(),
        )
        with pytest.raises(ProviderAPIError, match="provider_redirect_denied"):
            client.list_models(SERVICE)
        with pytest.raises(ScopeDeniedError):
            list(client.stream(ProviderRequest(ProviderSelection(SERVICE, MODEL), KEY), uuid4()))
        with pytest.raises(ProviderAPIError, match="protected_provider_response"):
            list(
                client.stream(
                    ProviderRequest(ProviderSelection(SERVICE, MODEL), "safe prompt"), uuid4()
                )
            )
        assert calls == ["GET", "POST"]
