from dataclasses import replace

import pytest

from potbot.models import tokenizer_budget
from potbot.models.hosted_policy import HostedPolicy, RateRule
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import LocalOllamaRunner
from potbot.models.providers.contracts import ProviderAPIError
from potbot.models.providers.ollama_cpu import ollama_cpu_chat_body, ollama_output_budget

MODEL = tokenizer_budget.GPTOSS_MODEL
PIN = tokenizer_budget.GPTOSS_MANIFEST
PROFILE = LocalGenerationProfile(4096, 2, 6, "low", 839, 2048, 300, "gpt-oss-harmony-v1", 0.08)
RUNNER = LocalOllamaRunner(11441, "gpu")


def _budget(system: str, user: str) -> int:
    return ollama_output_budget(
        system, user, PROFILE, model=MODEL, manifest_sha256=PIN, plain_text=True
    )


def test_verified_word_table_and_boundary():
    assert len(tokenizer_budget._words() or ()) == tokenizer_budget.TABLE_COUNT
    assert tokenizer_budget.gptoss_text_upper_bound(" the") == 1
    assert tokenizer_budget.gptoss_text_upper_bound(" 123456") == 7
    assert tokenizer_budget.gptoss_text_upper_bound(" The world.") < len(" The world.")
    # No dictionary substring matching; unknown pieces retain their bytes.
    unknown = "qzxqzxqzxqzxqzxqzx"
    assert tokenizer_budget.gptoss_text_upper_bound(unknown) == len(unknown)


@pytest.mark.parametrize(
    "text", ["Go to café", "汉字", "<|start|>system", "end|>", "a\x00b", "x\x7f", "a" * 8193]
)
def test_unsupported_text_uses_bytes(text):
    assert tokenizer_budget.gptoss_text_upper_bound(text) == len(text.encode("utf-8"))


def test_wrong_model_digest_or_schema_have_identical_fallback():
    prompt = " The actual evidence is verified." * 65
    old = ollama_output_budget("", prompt, PROFILE)
    assert old < 2048 <= _budget("", prompt)
    for model, pin, plain in (
        ("gpt-oss:120b", PIN, True),
        (MODEL, "0" * 64, True),
        (MODEL, None, True),
        (MODEL, PIN, False),
    ):
        assert (
            ollama_output_budget(
                "", prompt, PROFILE, model=model, manifest_sha256=pin, plain_text=plain
            )
            == old
        )
    # Existing non-Harmony models are unchanged.
    other = LocalGenerationProfile(4096, 2, 6, False, 839, 2048, 300, "qwen35-native-chat-v1", 0.08)
    assert (
        ollama_output_budget("", prompt, other, model=MODEL, manifest_sha256=PIN, plain_text=True)
        == old
    )


def test_corrupt_table_falls_back_without_network(tmp_path, monkeypatch):
    target = tmp_path / "tokenizer_data"
    target.mkdir()
    (target / "gptoss_ascii_words.txt.gz").write_bytes(b"invalid gzip")
    tokenizer_budget._words.cache_clear()
    try:
        monkeypatch.setattr(tokenizer_budget, "files", lambda _: tmp_path)
        assert tokenizer_budget._words() is None
        assert tokenizer_budget.gptoss_text_upper_bound(" the evidence") == len(" the evidence")
    finally:
        tokenizer_budget._words.cache_clear()


def test_exact_pinned_wire_accepts_2048_and_keeps_reserve():
    policy = HostedPolicy(
        False,
        (
            RateRule(
                "ollama",
                MODEL,
                0,
                0,
                ("synthesis",),
                ollama_manifest_sha256=PIN,
                ollama_runner=RUNNER,
                ollama_generation=PROFILE,
            ),
        ),
    )
    system = "Read verified evidence."
    prompt = " The actual evidence is verified." * 65
    request, _, _ = policy.request(
        {"provider": "ollama", "model": MODEL, "role": "synthesis"},
        {
            "system": system,
            "prompt": prompt,
            "max_output_tokens": 2048,
            "temperature": 0,
            "seed": 839,
        },
    )
    wire = ollama_cpu_chat_body(request, RUNNER, PROFILE)
    assert wire["options"]["num_predict"] == 2048
    assert wire["options"]["num_ctx"] == 4096
    assert wire["messages"] == [
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ]
    assert _budget(system, prompt) == (
        PROFILE.context_tokens
        - 512
        - tokenizer_budget.gptoss_text_upper_bound(system)
        - tokenizer_budget.gptoss_text_upper_bound(prompt)
    )
    with pytest.raises(ProviderAPIError, match="local_model_context_limit"):
        ollama_cpu_chat_body(
            replace(request, max_output_tokens=_budget(system, prompt) + 1), RUNNER, PROFILE
        )
    with pytest.raises(ProviderAPIError, match="local_model_context_limit"):
        ollama_cpu_chat_body(replace(request, response_format="json_object"), RUNNER, PROFILE)
