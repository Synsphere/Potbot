"""Official Cloudflare model IDs remain exact through the benchmark plan."""

from __future__ import annotations

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.agentic_model_bench import ModelTarget
from potbot.evaluation.qualification_queue import Trial
from potbot.models.providers.contracts import ProviderSelection

MODEL = "@cf/openai/gpt-oss-120b"
PROVIDER = "compatible-cloudflare"


def target(model=MODEL, **options):
    return ModelTarget(
        id="cloudflare-gpt-oss-120b",
        model=model,
        backend=options.pop("backend", "hosted"),
        roles=("coding",),
        revision="mock-exact-runtime-v1",
        provider=options.pop("provider", PROVIDER),
        **options,
    )


def test_exact_cloudflare_native_role_plan():
    selection = ProviderSelection(PROVIDER, MODEL, "chat_completions")
    trial = Trial(target(), "coding", "complex")
    development = trial.plan("screen")
    formal = trial.plan("qualification")
    assert selection.model == development.target.model == formal.target.model == MODEL
    assert len(development.cases) == 12
    assert len(formal.cases) == 53
    assert {key for key, _ in development.cases}.isdisjoint(key for key, _ in formal.cases)
    assert {probe.prompt for _, probe in development.cases}.isdisjoint(
        probe.prompt for _, probe in formal.cases
    )
    assert development.identity != formal.identity


@pytest.mark.parametrize(
    "model",
    [
        "@cf/author/../model",
        "@cf/author/model?billing=paid",
        "@cf//model",
        "@other/author/model",
        "@cf/author/model/extra",
    ],
)
def test_invalid_hosted_namespaces_rejected(model):
    with pytest.raises(InvalidInputError):
        target(model)


def test_namespaced_model_is_not_a_local_runtime_alias():
    with pytest.raises(InvalidInputError):
        target(backend="loopback_openai", provider=None, base_url="http://127.0.0.1:1234/v1")
