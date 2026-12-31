"""Synthetic signing fixtures exercise the gate; never call a model."""

from __future__ import annotations

import base64
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import home_direct_qualification as direct
from potbot.evaluation.home_free_text_bench import stage_cases
from potbot.security.public import public_identity_descriptor

NOW = datetime(2026, 12, 28, 5, 15, tzinfo=UTC)


def signed(key, statement):
    return {
        "statement": statement,
        "proof": {
            "identity": public_identity_descriptor(key.public_key().public_bytes_raw()),
            "signature": base64.b64encode(
                key.sign(direct.signing_message(statement).encode())
            ).decode(),
        },
    }


def profile():
    return {
        "schema": direct.PROFILE,
        "runtime_kind": "direct_llama_cpp_gguf_chat_v1",
        "model": {
            "id": "gemma4-fixture",
            "gguf_sha256": "1" * 64,
            "gguf_bytes": 1234,
            "quantization": "Q4",
            "tokenizer_sha256": "2" * 64,
            "chat_template_sha256": "3" * 64,
        },
        "runtime": {
            "binary_sha256": "4" * 64,
            "build_version": "fixture-b12977",
            "source_revision": "5" * 40,
            "dependency_manifest_sha256": "6" * 64,
            "launch_sha256": "7" * 64,
            "environment_sha256": "8" * 64,
            "rendering_sha256": "9" * 64,
            "transport": "direct_loopback_http",
            "device": "cpu",
            "device_configuration_sha256": "a" * 64,
        },
        "generation": {
            "context_tokens": 4096,
            "total_token_budget": 8192,
            "max_output_tokens": 128,
            "threads": 2,
            "gpu_layers": 0,
            "seed": 7,
            "temperature_bps": 0,
            "top_p_bps": 10000,
            "top_k": 40,
            "min_p_bps": 0,
            "repeat_penalty_bps": 10000,
            "repeat_last_n": 64,
            "presence_penalty_bps": 0,
            "frequency_penalty_bps": 0,
            "sampler_order": ["penalties", "top_k", "top_p", "temperature", "greedy"],
            "stop": [],
            "template_kwargs": {"enable_thinking": False},
        },
    }


def build_run(
    split="screen",
    level="standard",
    *,
    kind="synthetic_test",
    wrong=False,
    include_author=False,
    p_override=None,
):
    owner, observer = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    p = p_override or profile()
    m = direct.direct_manifest(
        p, source_revision="b" * 40, split=split, level=level, run_nonce="c" * 64
    )
    digest = content_hash(m)
    trust = {
        "schema": direct.TRUST,
        "evidence_kind": kind,
        "manifest_sha256": digest,
        "profile_sha256": m["profile_sha256"],
        "manifest_signer_sha256": public_identity_descriptor(owner.public_key().public_bytes_raw())[
            "signer_hash"
        ],
        "observer_signer_sha256": public_identity_descriptor(
            observer.public_key().public_bytes_raw()
        )["signer_hash"],
        "approved_at": (NOW - timedelta(hours=1)).isoformat(),
    }
    rows = []
    for i, (case, plan) in enumerate(
        zip(stage_cases(split=split, level=level), m["plan"], strict=True)
    ):
        request, packet = direct._wire(p, case)
        wire = canonical_json(request)
        # These are deliberately synthetic, not actual tokenizer/runtime observations.
        prompt = packet.system + "\n" + packet.user
        if p["schema"] == direct.PROFILE_V3:
            prompt += direct.PURE_GENERATION_PROMPT
        tokens = [1, 2, 3]
        start = (NOW - timedelta(minutes=30) + timedelta(seconds=2 * i)).isoformat()
        end = (NOW - timedelta(minutes=30) + timedelta(seconds=2 * i + 1)).isoformat()
        intent = content_hash({"manifest": digest, "case": case.id, "sequence": i})
        disp = {
            "schema": direct.DISPATCH,
            "manifest_sha256": digest,
            "profile_sha256": m["profile_sha256"],
            "case_id": case.id,
            "intent_id": intent,
            "sequence": i,
            "packet_sha256": packet.identity,
            "wire_sha256": plan["wire_sha256"],
            "rendered_prompt_sha256": sha256(prompt.encode()).hexdigest(),
            "token_ids_sha256": content_hash(tokens),
            "prompt_tokens": len(tokens),
            "observed_gguf_sha256": p["model"]["gguf_sha256"],
            "observed_runtime_sha256": content_hash(p["runtime"]),
            "owner_identity_sha256": "d" * 64,
            "timestamp": start,
        }
        response = canonical_json(
            {
                "model": p["model"]["id"],
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "wrong" if wrong else case.accepted[0],
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": len(tokens),
                    "completion_tokens": 1,
                    "total_tokens": len(tokens) + 1,
                },
            }
        )
        term = {
            "schema": direct.TERMINAL,
            "manifest_sha256": digest,
            "intent_id": intent,
            "dispatch_sha256": content_hash(disp),
            "owner_identity_sha256": disp["owner_identity_sha256"],
            "raw_response_sha256": sha256(response.encode()).hexdigest(),
            "observed_gguf_sha256": disp["observed_gguf_sha256"],
            "observed_runtime_sha256": disp["observed_runtime_sha256"],
            "state": "completed",
            "timestamp": end,
        }
        extra = {}
        if p["schema"] in (direct.PROFILE_V2, direct.PROFILE_V3):
            observation = native_observation(p, request)
            reply = json.loads(response)
            reply["__verbose"] = {
                "generation_settings": json.loads(observation["raw_settings_json"]),
                "content": reply["choices"][0]["message"]["content"],
            }
            if p["schema"] == direct.PROFILE_V3:
                tokens_out = [42, direct.PURE_EOS_ID]
                settings = json.loads(observation["raw_settings_json"])
                settings["generation_prompt"] = direct.PURE_GENERATION_PROMPT
                observation["raw_settings_json"] = canonical_json(settings)
                reply["__verbose"].update(
                    generation_settings=settings,
                    prompt=prompt,
                    stop_type="eos",
                    stop=True,
                    stopping_word="",
                    truncated=False,
                    tokens=tokens_out,
                    tokens_predicted=2,
                )
                reply["usage"].update(completion_tokens=2, total_tokens=len(tokens) + 2)
                token_observation = pure_observation(p, disp, reply)
                extra["native_token_observation"] = token_observation
                term["native_token_observation_sha256"] = content_hash(token_observation)
            response = canonical_json(reply)
            term["raw_response_sha256"] = sha256(response.encode()).hexdigest()
            term["native_sampling_observation_sha256"] = content_hash(observation)
            extra["native_sampling_observation"] = observation
        rows.append(
            {
                **extra,
                "dispatch": signed(observer, disp),
                "terminal": signed(observer, term),
                "wire_json": wire,
                "rendered_prompt": prompt,
                "token_ids": tokens,
                "raw_response": response,
            }
        )
    result = (trust, signed(owner, m), rows, observer)
    return (*result, owner) if include_author else result


def test_complete_screen_is_advisory_only():
    t, m, rows, _ = build_run()
    result = direct.verify_direct_home_run(t, m, rows, now=NOW)
    assert result["proof_verified"]
    assert result["strict_grade"]["passed"] == 12
    assert not result["qualification_eligible"] and not result["live_routing_granted"]
    assert "not_formal_holdout" in result["blockers"]
    assert "direct_runtime_formal_authority_not_implemented" in result["blockers"]


@pytest.mark.parametrize("level,n", [("standard", 110), ("complex", 53)])
def test_strict_holdout_horizon_unchanged_and_no_synthetic_promotion(level, n):
    t, m, rows, _ = build_run("holdout", level)
    result = direct.verify_direct_home_run(t, m, rows, now=NOW)
    assert result["strict_grade"]["total"] == n and result["strict_grade"]["threshold_met"]
    assert not result["qualification_eligible"] and "synthetic_fixture" in result["blockers"]


def test_even_operator_attested_fixture_cannot_activate_direct_route():
    t, m, rows, _ = build_run("holdout", "complex", kind="operator_observed_direct_runtime")
    result = direct.verify_direct_home_run(t, m, rows, now=NOW)
    assert result["strict_grade"]["threshold_met"]
    assert result["blockers"] == ["direct_runtime_formal_authority_not_implemented"]
    assert not result["automatically_promoted"]


def test_wrong_answers_cannot_pass_existing_strict_gate():
    t, m, rows, _ = build_run("holdout", "complex", wrong=True)
    result = direct.verify_direct_home_run(t, m, rows, now=NOW)
    assert not result["strict_grade"]["threshold_met"]
    assert "strict_existing_threshold_not_met" in result["blockers"]


@pytest.mark.parametrize(
    "change",
    [
        ("runtime_kind", "ollama"),
        ("schema", "potbot.ollama-profile/1"),
    ],
)
def test_runtime_namespace_cannot_be_ollama_or_private_worker(change):
    p = profile()
    p[change[0]] = change[1]
    with pytest.raises(InvalidInputError):
        direct.direct_profile(p)


def test_exact_profile_changes_identity_and_context_guard():
    p = profile()
    m = direct.direct_manifest(
        p, source_revision="a" * 40, split="screen", level="standard", run_nonce="b" * 64
    )
    p["runtime"]["binary_sha256"] = "e" * 64
    n = direct.direct_manifest(
        p, source_revision="a" * 40, split="screen", level="standard", run_nonce="b" * 64
    )
    assert m["profile_sha256"] != n["profile_sha256"]
    p["generation"]["gpu_layers"] = 99
    with pytest.raises(InvalidInputError, match="CPU/GPU"):
        direct.direct_profile(p)


@pytest.mark.parametrize("field", ["wire_json", "rendered_prompt", "token_ids", "raw_response"])
def test_tampered_raw_evidence_fails_closed(field):
    t, m, rows, _ = build_run()
    if field == "token_ids":
        rows[0][field] = [1, 2, 4]
    else:
        rows[0][field] += " "
    with pytest.raises(InvalidInputError):
        direct.verify_direct_home_run(t, m, rows, now=NOW)


def test_incomplete_or_duplicate_or_reordered_attempts_rejected():
    t, m, rows, _ = build_run()
    for bad in (rows[:-1], rows + [rows[0]], list(reversed(rows)), [rows[0], rows[0], *rows[2:]]):
        with pytest.raises(InvalidInputError):
            direct.verify_direct_home_run(t, m, bad, now=NOW)


@pytest.mark.parametrize(
    "field,value",
    [
        ("observed_gguf_sha256", "f" * 64),
        ("observed_runtime_sha256", "f" * 64),
        ("packet_sha256", "f" * 64),
        ("profile_sha256", "f" * 64),
    ],
)
def test_even_resigned_mismatched_dispatch_rejected(field, value):
    t, m, rows, observer = build_run()
    statement = deepcopy(rows[0]["dispatch"]["statement"])
    statement[field] = value
    rows[0]["dispatch"] = signed(observer, statement)
    with pytest.raises(InvalidInputError):
        direct.verify_direct_home_run(t, m, rows, now=NOW)


@pytest.mark.parametrize("state", ["uncertain", "unsent", "unknown"])
def test_nonterminal_even_signed_never_verifies(state):
    t, m, rows, observer = build_run()
    statement = deepcopy(rows[0]["terminal"]["statement"])
    statement["state"] = state
    rows[0]["terminal"] = signed(observer, statement)
    with pytest.raises(InvalidInputError):
        direct.verify_direct_home_run(t, m, rows, now=NOW)


def test_changed_owner_even_resigned_is_rejected():
    t, m, rows, observer = build_run()
    d = deepcopy(rows[1]["dispatch"]["statement"])
    d["owner_identity_sha256"] = "e" * 64
    rows[1]["dispatch"] = signed(observer, d)
    e = deepcopy(rows[1]["terminal"]["statement"])
    e["owner_identity_sha256"] = "e" * 64
    e["dispatch_sha256"] = content_hash(d)
    rows[1]["terminal"] = signed(observer, e)
    with pytest.raises(InvalidInputError, match="owner changed"):
        direct.verify_direct_home_run(t, m, rows, now=NOW)


def test_over_context_token_ids_rejected_even_before_signature():
    t, m, rows, _ = build_run()
    rows[0]["token_ids"] = [1] * 4096
    with pytest.raises(InvalidInputError, match="context bound"):
        direct.verify_direct_home_run(t, m, rows, now=NOW)


def test_nonempty_thinking_never_stripped_even_resigned():
    t, m, rows, observer = build_run()
    import json

    raw = json.loads(rows[0]["raw_response"])
    raw["choices"][0]["message"]["content"] = "<think>reason</think>OK"
    rows[0]["raw_response"] = canonical_json(raw)
    term = rows[0]["terminal"]["statement"]
    term["raw_response_sha256"] = sha256(rows[0]["raw_response"].encode()).hexdigest()
    rows[0]["terminal"] = signed(observer, term)
    with pytest.raises(InvalidInputError, match="thinking"):
        direct.verify_direct_home_run(t, m, rows, now=NOW)


def offline_fixture(*, split="holdout", kind="operator_observed_direct_runtime", wrong=False):
    t, m, rows, observer, operator = build_run(
        split, "complex", kind=kind, wrong=wrong, include_author=True
    )
    manifest = m["statement"]
    first = rows[0]["dispatch"]["statement"]
    p = manifest["profile"]
    attestation = {
        "schema": direct.OWNER_ATTESTATION,
        "manifest_sha256": t["manifest_sha256"],
        "profile_sha256": t["profile_sha256"],
        "owner_identity_sha256": first["owner_identity_sha256"],
        "observed_gguf_sha256": p["model"]["gguf_sha256"],
        "observed_runtime_sha256": content_hash(p["runtime"]),
        "observed_tokenizer_sha256": p["model"]["tokenizer_sha256"],
        "observed_template_sha256": p["model"]["chat_template_sha256"],
        # Ephemeral unit fixture values, never a real native custody attestation.
        "native_owner_observation_sha256": "1" * 64,
        "artifact_verification_sha256": "2" * 64,
        "tokenizer_template_verification_sha256": "3" * 64,
        "transport_verification_sha256": "4" * 64,
        "observed_at": (NOW - timedelta(minutes=45)).isoformat(),
    }
    a = signed(observer, attestation)
    release = {
        "schema": direct.OFFLINE_RELEASE,
        "scope": "offline_home_quality_only",
        "trust_sha256": content_hash(t),
        "manifest_sha256": t["manifest_sha256"],
        "profile_sha256": t["profile_sha256"],
        "owner_attestation_sha256": content_hash(a),
        "grader_sha256": manifest["grader_sha256"],
        "specialization": "free_text_synthesis",
        "difficulty": "complex",
        "case_count": 53,
        "target_bps": 9000,
        "released_at": (NOW - timedelta(minutes=40)).isoformat(),
    }
    return t, m, rows, a, signed(operator, release), operator, observer


def test_offline_quality_gate_only_with_external_operator_pin_and_pre_dispatch_release():
    t, m, rows, a, release, _, _ = offline_fixture()
    result = direct.verify_offline_direct_home_quality(
        t,
        m,
        rows,
        a,
        release,
        registered_operator_signer_sha256=t["manifest_signer_sha256"],
        now=NOW,
    )
    assert result["offline_quality_verified"]
    assert result["artifact"]["kind"] == "direct_gguf_profile"
    assert result["case_count"] == 53 and result["passed"] == 53
    assert not result["live_routing_granted"] and not result["production_authority"]
    assert not result["catalogue_inserted"]


def test_offline_quality_wrong_external_pin_rejected():
    t, m, rows, a, release, _, _ = offline_fixture()
    with pytest.raises(InvalidInputError, match="registered operator"):
        direct.verify_offline_direct_home_quality(
            t, m, rows, a, release, registered_operator_signer_sha256="f" * 64, now=NOW
        )


@pytest.mark.parametrize(
    "options", [{"split": "screen"}, {"kind": "synthetic_test"}, {"wrong": True}]
)
def test_no_screen_synthetic_or_failing_holdout_receipt(options):
    t, m, rows, a, release, _, _ = offline_fixture(**options)
    with pytest.raises(InvalidInputError):
        direct.verify_offline_direct_home_quality(
            t,
            m,
            rows,
            a,
            release,
            registered_operator_signer_sha256=t["manifest_signer_sha256"],
            now=NOW,
        )


def test_post_dispatch_operator_release_is_not_preapproval():
    t, m, rows, a, release, operator, _ = offline_fixture()
    release["statement"]["released_at"] = NOW.isoformat()
    release = signed(operator, release["statement"])
    with pytest.raises(InvalidInputError, match="not pre-dispatch"):
        direct.verify_offline_direct_home_quality(
            t,
            m,
            rows,
            a,
            release,
            registered_operator_signer_sha256=t["manifest_signer_sha256"],
            now=NOW,
        )


def test_changed_owner_attestation_not_accepted_even_with_resigned_release():
    t, m, rows, a, release, operator, observer = offline_fixture()
    a["statement"]["observed_template_sha256"] = "f" * 64
    a = signed(observer, a["statement"])
    release["statement"]["owner_attestation_sha256"] = content_hash(a)
    release = signed(operator, release["statement"])
    with pytest.raises(InvalidInputError):
        direct.verify_offline_direct_home_quality(
            t,
            m,
            rows,
            a,
            release,
            registered_operator_signer_sha256=t["manifest_signer_sha256"],
            now=NOW,
        )


def test_owner_attestation_and_operator_release_mandatory():
    t, m, rows, a, release, _, _ = offline_fixture()
    for bad_attestation, bad_release in [(None, release), (a, None)]:
        with pytest.raises(InvalidInputError):
            direct.verify_offline_direct_home_quality(
                t,
                m,
                rows,
                bad_attestation,
                bad_release,
                registered_operator_signer_sha256=t["manifest_signer_sha256"],
                now=NOW,
            )


def test_canonical_python_source_hash_is_portable_but_exact_code_stays_bound():
    source = b"def f():\n    return 1\n"
    assert direct.canonical_source_sha256(source) == direct.canonical_source_sha256(
        source.replace(b"\n", b"\r\n")
    )
    assert direct.canonical_source_sha256(source) != direct.canonical_source_sha256(
        source.replace(b"1", b"2")
    )


def native_profile():
    p = profile()
    p.update(
        schema=direct.PROFILE_V2,
        runtime_kind="direct_llama_cpp_gguf_chat_v2",
        adapter={
            "kind": "plain-output-addendum-v1",
            "system_addendum_sha256": direct.PLAIN_ADDENDUM_SHA256,
        },
        native_sampling={
            "schema": direct.NATIVE_SAMPLING_SCHEMA,
            "parameters": deepcopy(direct.NATIVE_EXPLICIT_PARAMETERS),
            "effective_chain": list(direct.NATIVE_EFFECTIVE_CHAIN),
        },
    )
    p["runtime"]["source_revision"] = "1579b02545274244eb159d204218d8dfab37baf0"
    p["generation"].update(
        sampler_order=list(direct.NATIVE_SAMPLER_ORDER), top_p_bps=9500, min_p_bps=500
    )
    return p


def native_observation(p, request):
    settings = deepcopy(p["native_sampling"]["parameters"])
    for key in (
        "seed",
        "temperature",
        "top_k",
        "top_p",
        "min_p",
        "repeat_penalty",
        "repeat_last_n",
        "presence_penalty",
        "frequency_penalty",
        "samplers",
        "stop",
        "max_tokens",
        "stream",
    ):
        settings[key] = request[key]
    settings.update(
        logit_bias=[],
        top_p=0.949999988079071,
        lora=[],
        reasoning_format="none",
        reasoning_in_content=False,
    )
    settings["speculative.types"] = "none"
    return {
        "schema": direct.NATIVE_OBSERVATION_SCHEMA,
        "source": "independent_owner_bound_runtime",
        "sampler_chain": list(direct.NATIVE_EFFECTIVE_CHAIN),
        "raw_settings_json": canonical_json(settings),
        "native_trace": "fixture sampler chain: " + " -> ".join(direct.NATIVE_EFFECTIVE_CHAIN),
    }


def test_explicit_native_profile_and_signed_receipts():
    p = native_profile()
    case = stage_cases(split="screen", level="standard")[0]
    native, packet = direct._wire(p, case)
    old, _ = direct._wire(profile(), case)
    assert (
        direct.PLAIN_ADDENDUM_SHA256
        == "29da74d37d846934b866cb572954528a8a06bd8319c22356a4e8438d2e64ebc5"
    )
    assert native["messages"][0]["content"] == packet.system + "\n\n" + direct.PLAIN_ADDENDUM
    assert old["messages"][0]["content"] == packet.system
    assert "dry_multiplier" not in old and "greedy" not in native["samplers"]
    assert native["verbose"] is True and native["reasoning_format"] == "none"
    assert "verbose" not in old and "reasoning_format" not in old
    assert all(native[k] == v for k, v in direct.NATIVE_EXPLICIT_PARAMETERS.items())
    t, m, rows, _ = build_run(p_override=p)
    result = direct.verify_direct_home_run(t, m, rows, now=NOW)
    assert result["proof_verified"] and not result["qualification_eligible"]
    assert p["model"]["tokenizer_sha256"] != p["model"]["chat_template_sha256"]


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_adapter",
        "changed_addendum",
        "missing_parameter",
        "greedy",
        "unexpected_stage",
        "runtime_revision",
    ],
)
def test_invalid_native_profile(mutation):
    p = native_profile()
    if mutation == "missing_adapter":
        del p["adapter"]
    elif mutation == "changed_addendum":
        p["adapter"]["system_addendum_sha256"] = "0" * 64
    elif mutation == "missing_parameter":
        del p["native_sampling"]["parameters"]["dry_multiplier"]
    elif mutation == "greedy":
        p["generation"]["sampler_order"].append("greedy")
    elif mutation == "unexpected_stage":
        p["native_sampling"]["effective_chain"].append("unexpected")
    else:
        p["runtime"]["source_revision"] = "0" * 40
    with pytest.raises(InvalidInputError):
        direct.direct_profile(p)


@pytest.mark.parametrize(
    "mutation", ["missing", "setting", "stage", "trace", "missing_setting", "unsigned_change"]
)
def test_native_actual_observation_fences(mutation):
    t, m, rows, observer = build_run(p_override=native_profile())
    row = rows[0]
    o = row["native_sampling_observation"]
    if mutation == "missing":
        del row["native_sampling_observation"]
    elif mutation in ("setting", "missing_setting", "unsigned_change"):
        settings = json.loads(o["raw_settings_json"])
        if mutation == "setting":
            settings["top_p"] = 0.91
        elif mutation == "missing_setting":
            del settings["dry_multiplier"]
        else:
            settings["unrelated_native_timing"] = 4
        o["raw_settings_json"] = canonical_json(settings)
    elif mutation == "stage":
        o["sampler_chain"].append("unexpected")
    else:
        o["native_trace"] += " -> unexpected"
    if mutation not in ("missing", "unsigned_change"):
        term = row["terminal"]["statement"]
        term["native_sampling_observation_sha256"] = content_hash(o)
        row["terminal"] = signed(observer, term)
    with pytest.raises(InvalidInputError):
        direct.verify_direct_home_run(t, m, rows, now=NOW)


@pytest.mark.parametrize(
    "change", ["wrong_reasoning_format", "hidden_thought", "missing_report", "different_settings"]
)
def test_native_terminal_must_match_retained_actual_settings_and_content(change):
    t, m, rows, observer = build_run(p_override=native_profile())
    row = rows[0]
    reply = json.loads(row["raw_response"])
    observation = row["native_sampling_observation"]
    if change == "wrong_reasoning_format":
        settings = json.loads(observation["raw_settings_json"])
        settings["reasoning_format"] = "deepseek"
        observation["raw_settings_json"] = canonical_json(settings)
        reply["__verbose"]["generation_settings"] = settings
    elif change == "hidden_thought":
        reply["__verbose"]["content"] = "<think>Hidden</think>" + reply["__verbose"]["content"]
    elif change == "missing_report":
        del reply["__verbose"]
    else:
        reply["__verbose"]["generation_settings"]["top_p"] = 0.31
    row["raw_response"] = canonical_json(reply)
    term = row["terminal"]["statement"]
    term["raw_response_sha256"] = sha256(row["raw_response"].encode()).hexdigest()
    term["native_sampling_observation_sha256"] = content_hash(observation)
    row["terminal"] = signed(observer, term)
    with pytest.raises(InvalidInputError):
        direct.verify_direct_home_run(t, m, rows, now=NOW)


@pytest.mark.parametrize(
    "actual,expected,valid",
    [
        (0, 0.0, True),
        (1, 1.0, True),
        (0.949999988079071, 0.95, True),
        (0.949, 0.95, False),
        (True, 1.0, False),
        ("0", 0.0, False),
        (float("inf"), 0.0, False),
        (float("nan"), 0.0, False),
        (1.0, 1, False),
        (True, 1, False),
        (1, True, False),
    ],
)
def test_native_float_only_typed_binary32(actual, expected, valid):
    assert direct._observed_value_matches(actual, expected) is valid


def pure_profile():
    p = native_profile()
    p.update(schema=direct.PROFILE_V3, runtime_kind="direct_llama_cpp_gguf_chat_v3")
    p["model"] = {
        "id": "qwen3.5:9b-q4_K_M",
        "gguf_sha256": direct.PURE_GGUF_SHA256,
        "gguf_bytes": 5629109120,
        "quantization": "Q4_K_M",
        "tokenizer_sha256": direct.PURE_TOKENIZER_SHA256,
        "chat_template_sha256": direct.PURE_TEMPLATE_SHA256,
    }
    descriptor = {
        "binary_sha256": direct.PURE_BINARY_SHA256,
        "gguf_sha256": direct.PURE_GGUF_SHA256,
        "argv": list(direct.PURE_LAUNCH_ARGS),
    }
    p["runtime"].update(
        binary_sha256=direct.PURE_BINARY_SHA256,
        device="gpu",
        launch_sha256=content_hash(descriptor),
    )
    p["generation"].update(max_output_tokens=256, gpu_layers=16, seed=839)
    p["native_token_integrity"] = {
        "schema": direct.PURE_TOKEN_SCHEMA,
        "launch_descriptor": descriptor,
    }
    return p


def pure_observation(p, disp, reply):
    content = reply["__verbose"]["content"]
    ids = reply["__verbose"]["tokens"]
    log = [
        "llama_model_loader: tokenizer.ggml.eos_token_id u32 = 248046",
        "print_info: EOS token = 248046 '<|im_end|>'",
    ]
    log.extend(f"print_info: EOG token = {k} '{v}'" for k, v in direct.PURE_EOG.items())
    return {
        "schema": direct.PURE_TOKEN_OBSERVATION,
        "source": "independent_owner_bound_runtime",
        "owner_identity_sha256": disp["owner_identity_sha256"],
        "intent_id": disp["intent_id"],
        "observed_gguf_sha256": p["model"]["gguf_sha256"],
        "observed_tokenizer_sha256": p["model"]["tokenizer_sha256"],
        "observed_runtime_sha256": content_hash(p["runtime"]),
        "observed_launch_descriptor": deepcopy(p["native_token_integrity"]["launch_descriptor"]),
        "startup_tokenizer_trace": "\n".join(log),
        "full_decode": {
            "request_token_ids": ids,
            "raw_response_json": canonical_json({"content": content + direct.PURE_EOS_PIECE}),
        },
        "body_decode": {
            "request_token_ids": ids[:-1],
            "raw_response_json": canonical_json({"content": content}),
        },
    }


def test_pure_v3_complete_signed_synthetic_screen_no_qualification():
    p = pure_profile()
    case = stage_cases(split="screen", level="standard")[0]
    request, _ = direct._wire(p, case)
    old, _ = direct._wire(native_profile(), case)
    assert request["return_tokens"] is True and "return_tokens" not in old
    t, m, rows, _ = build_run(p_override=p)
    result = direct.verify_direct_home_run(t, m, rows, now=NOW)
    assert result["proof_verified"] and not result["qualification_eligible"]


@pytest.mark.parametrize("change", ["tokenizer", "template", "launch", "missing_flag", "binary"])
def test_pure_v3_profile_exact_identity(change):
    p = pure_profile()
    if change == "tokenizer":
        p["model"]["tokenizer_sha256"] = "0" * 64
    elif change == "template":
        p["model"]["chat_template_sha256"] = "0" * 64
    elif change == "launch":
        p["runtime"]["launch_sha256"] = "0" * 64
    elif change == "missing_flag":
        p["native_token_integrity"]["launch_descriptor"]["argv"].remove("--skip-chat-parsing")
        p["runtime"]["launch_sha256"] = content_hash(
            p["native_token_integrity"]["launch_descriptor"]
        )
    else:
        p["runtime"]["binary_sha256"] = "0" * 64
    with pytest.raises(InvalidInputError):
        direct.direct_profile(p)


@pytest.mark.parametrize(
    "change",
    [
        "missing_eos_log",
        "wrong_eos_piece",
        "duplicate_eos_log",
        "wrong_metadata",
        "missing_eog",
        "wrong_owner",
        "wrong_intent",
        "wrong_tokenizer",
        "wrong_launch",
        "missing_ids",
        "wrong_last",
        "embedded_eos",
        "embedded_eog",
        "arbitrary_suffix",
        "hidden_thought",
        "decode_wrong_ids",
        "wrong_body_decode",
        "wrong_stop",
        "wrong_count",
        "wrong_prompt",
        "wrong_scaffold",
    ],
)
def test_pure_v3_rejects_inconsistent_or_unobserved_eos(change):
    p = pure_profile()
    t, m, rows, observer = build_run(p_override=p)
    row = rows[0]
    reply = json.loads(row["raw_response"])
    v = reply["__verbose"]
    o = row["native_token_observation"]
    disp = row["dispatch"]["statement"]
    if change == "missing_eos_log":
        o["startup_tokenizer_trace"] = o["startup_tokenizer_trace"].replace(
            "print_info: EOS token", "unverified"
        )
    elif change == "wrong_eos_piece":
        o["startup_tokenizer_trace"] = o["startup_tokenizer_trace"].replace(
            "EOS token = 248046 '<|im_end|>'", "EOS token = 248046 'other'"
        )
    elif change == "duplicate_eos_log":
        o["startup_tokenizer_trace"] += "\nprint_info: EOS token = 248046 '<|im_end|>'"
    elif change == "wrong_metadata":
        o["startup_tokenizer_trace"] = o["startup_tokenizer_trace"].replace(
            "u32 = 248046", "u32 = 1"
        )
    elif change == "missing_eog":
        o["startup_tokenizer_trace"] = o["startup_tokenizer_trace"].replace(
            "print_info: EOG token = 248065", "unverified"
        )
    elif change in ("wrong_owner", "wrong_intent", "wrong_tokenizer"):
        key = {
            "wrong_owner": "owner_identity_sha256",
            "wrong_intent": "intent_id",
            "wrong_tokenizer": "observed_tokenizer_sha256",
        }[change]
        o[key] = "0" * 64
    elif change == "wrong_launch":
        o["observed_launch_descriptor"]["argv"].remove("--skip-chat-parsing")
    elif change == "missing_ids":
        del v["tokens"]
    elif change in ("wrong_last", "embedded_eos", "embedded_eog"):
        v["tokens"] = {
            "wrong_last": [42, 43],
            "embedded_eos": [direct.PURE_EOS_ID, direct.PURE_EOS_ID],
            "embedded_eog": [248044, direct.PURE_EOS_ID],
        }[change]
        o.update(pure_observation(p, disp, reply))
    elif change == "arbitrary_suffix":
        o["full_decode"]["raw_response_json"] = canonical_json({"content": v["content"] + "extra"})
    elif change == "hidden_thought":
        v["content"] += "<think>hidden</think>"
    elif change == "decode_wrong_ids":
        o["full_decode"]["request_token_ids"] = [1, direct.PURE_EOS_ID]
    elif change == "wrong_body_decode":
        o["body_decode"]["raw_response_json"] = canonical_json({"content": "wrong"})
    elif change == "wrong_stop":
        v["stop_type"] = "word"
    elif change == "wrong_count":
        v["tokens_predicted"] = 1
    elif change == "wrong_prompt":
        v["prompt"] = "wrong" + direct.PURE_GENERATION_PROMPT
    else:
        v["generation_settings"]["generation_prompt"] = "wrong"
        row["native_sampling_observation"]["raw_settings_json"] = canonical_json(
            v["generation_settings"]
        )
    row["raw_response"] = canonical_json(reply)
    term = row["terminal"]["statement"]
    term["raw_response_sha256"] = sha256(row["raw_response"].encode()).hexdigest()
    term["native_token_observation_sha256"] = content_hash(o)
    term["native_sampling_observation_sha256"] = content_hash(row["native_sampling_observation"])
    row["terminal"] = signed(observer, term)
    with pytest.raises(InvalidInputError):
        direct.verify_direct_home_run(t, m, rows, now=NOW)
