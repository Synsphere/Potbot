"""Pinned native Ollama variants cannot quietly infer as their base."""

from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from dataclasses import replace

import httpx
import pytest

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.evaluation.routing_discovery import local_candidates
from potbot.models.hosted_catalog import HostedModelDirectory
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.providers.client import HostedProviderClient
from potbot.models.providers.contracts import ProviderAPIError

BASE = "a" * 64
ARTIFACT = "b" * 64
ALIAS = "field-agent:adapted"
PREFIX = "application/vnd.ollama.image."


def write_manifest(path, layers):
    contents = json.dumps(
        {
            "schemaVersion": 2,
            "layers": [
                {"mediaType": PREFIX + kind, "digest": "sha256:" + digest, "size": 100}
                for kind, digest in layers
            ],
        },
        separators=(",", ":"),
    ).encode()
    path.write_bytes(contents)
    return hashlib.sha256(contents).hexdigest()


def make_rule(tmp_path, kind="lora", layers=None):
    base, deployed = tmp_path / "base-manifest", tmp_path / "deployment-manifest"
    base_pin = write_manifest(base, [("model", BASE)])
    if layers is None:
        layers = (
            [("model", BASE), ("adapter", ARTIFACT)] if kind == "lora" else [("model", ARTIFACT)]
        )
    deployed_pin = write_manifest(deployed, layers)
    return RateRule.from_dict(
        {
            "provider": "ollama",
            "model": ALIAS,
            "input_microunits_per_million": 0,
            "output_microunits_per_million": 0,
            "ollama_manifest_sha256": deployed_pin,
            "roles": ["reasoning"],
            "local_variant": {
                "kind": kind,
                "base_model": "field-agent:base",
                "base_manifest_sha256": base_pin,
                "artifact_sha256": ARTIFACT,
                "base_manifest_path": str(base),
                "deployment_manifest_path": str(deployed),
            },
        }
    )


@pytest.mark.parametrize("kind", ["checkpoint", "lora"])
def test_operator_policy_pins_and_scope(tmp_path, kind):
    rule = make_rule(tmp_path, kind)
    assert RateRule.from_dict(rule.to_dict()) == rule
    policy = HostedPolicy(rules=(rule,))
    request, _, _ = policy.request(
        {"provider": "ollama", "model": ALIAS, "role": "reasoning"}, {"prompt": "Compare cues."}
    )
    policy.authorize(request)
    assert (
        rule.local_variant.public_view(rule.ollama_manifest_sha256)["identity_sha256"]
        != rule.ollama_manifest_sha256
    )
    with pytest.raises(InvalidInputError):
        replace(rule, model=rule.local_variant.base_model)
    with pytest.raises(InvalidInputError):
        replace(rule, provider="openai", ollama_manifest_sha256=None)


@pytest.mark.parametrize(
    "layers",
    [
        [("model", BASE), ("template", "d" * 64)],
        [("model", ARTIFACT), ("adapter", ARTIFACT)],
        [("model", BASE), ("adapter", ARTIFACT), ("adapter", "c" * 64)],
        [("model", BASE), ("adapter", "c" * 64)],
    ],
)
def test_wrong_weight_or_adapter_cannot_attest(tmp_path, layers):
    rule = make_rule(tmp_path, layers=layers)
    with pytest.raises(StateMismatchError):
        HostedPolicy(rules=(rule,)).verify_local_variant(ALIAS, rule.ollama_manifest_sha256)


def test_live_preflight_dispatch_and_discovery_fail_closed(tmp_path):
    rule = make_rule(tmp_path)
    policy = HostedPolicy(rules=(rule,))
    request, _, _ = policy.request(
        {"provider": "ollama", "model": ALIAS, "role": "reasoning"}, {"prompt": "Compare cues."}
    )
    hosted = HostedProviderClient(
        lambda _: "", authorize=policy.authorize, **policy.transport_options()
    )
    calls = []
    installed = {"name": ALIAS, "digest": rule.ollama_manifest_sha256, "size": 1024, "size_vram": 0}

    def http(incoming):
        calls.append(incoming.url.path)
        if incoming.url.path == "/api/ps":
            # Prove the second pre-dispatch verification cancels the real POST.
            rule.local_variant.deployment_manifest_path.write_text("{}")
        return httpx.Response(200, json={"models": [installed]})

    with httpx.Client(transport=httpx.MockTransport(http), trust_env=False) as client:
        hosted._client = client
        hosted._check_local_model(request)
        scored = local_candidates([installed], policy)
        assert len(scored) == 1 and scored[0].profile and scored[0].granted
        with pytest.raises(ProviderAPIError, match="unverified_local_model_variant") as denied:
            list(hosted._local_events(request, lambda: False))
        assert denied.value.dispatched is False
        assert calls == ["/api/tags", "/api/tags", "/api/ps"]
        assert not local_candidates([installed], policy)


def test_read_only_catalog_never_exposes_paths(tmp_path):
    rule = make_rule(tmp_path)
    policy = HostedPolicy(rules=(rule,))

    class DB:
        @contextmanager
        def transaction(self, _context):
            yield object()

    class Credentials:
        def configured(self, _provider):
            return False

    from types import SimpleNamespace
    from uuid import uuid4

    directory = HostedModelDirectory(DB(), policy, Credentials())
    catalog = directory.catalog(SimpleNamespace(workspace_id=uuid4()))
    variant = next(x for x in catalog["local_models"] if x["canonical_model"] == ALIAS)
    matching = next(x for x in catalog["models"] if x["model"] == ALIAS)
    assert variant["variant"]["kind"] == "lora"
    assert variant["verification"] == "operator_configured_verify_on_use"
    assert matching["generation_enabled"] is True and matching["qualified"] is False
    assert "manifest_path" not in json.dumps(catalog)
