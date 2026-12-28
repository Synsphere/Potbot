"""Synthetic signing fixtures exercise the gate; never call a model."""

from __future__ import annotations

import base64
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
    split="screen", level="standard", *, kind="synthetic_test", wrong=False, include_author=False
):
    owner, observer = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    p = profile()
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
        rows.append(
            {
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
