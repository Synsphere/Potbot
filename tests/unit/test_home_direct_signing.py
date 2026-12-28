"""Ephemeral unit fixture identities only; no actual key enrollment."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation import home_direct_qualification as direct
from potbot.evaluation import home_direct_signing as cli

NOW = datetime(2026, 12, 28, 5, 0, tzinfo=UTC)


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


@pytest.fixture
def plan():
    operator = Ed25519PrivateKey.generate()
    observer = Ed25519PrivateKey.generate()
    o = cli._key_descriptor(operator)
    v = cli._key_descriptor(observer)
    draft = cli.prepare_plan(
        profile(),
        source_revision="a" * 40,
        level="standard",
        run_nonce="b" * 64,
        operator_public=o,
        operator_pin=o["signer_hash"],
        observer_public=v,
        observer_pin=v["signer_hash"],
    )
    return draft, operator, observer, o["signer_hash"], v["signer_hash"]


def approve(plan):
    draft, operator, _, o, v = plan
    return cli.approve_plan(
        draft, operator_pin=o, observer_pin=v, key=operator, approved_at=NOW.isoformat()
    )


def test_plan_draft_is_unsigned_and_unapproved(plan):
    draft, _, _, _, _ = plan
    assert draft["authority_granted"] is False
    assert draft["manifest"]["split"] == "holdout"
    assert len(draft["manifest"]["plan"]) == 110
    assert "proof" not in draft


def test_actual_approved_plan_is_signed_but_no_execution_release(plan):
    approved = approve(plan)
    _, _, _, o, v = plan
    trust, manifest = cli._check_approved(approved, o, v)
    assert trust["manifest_sha256"] == content_hash(manifest)
    assert approved["offline_release_granted"] is False


def test_wrong_key_cannot_sign_plan(plan):
    draft, _, observer, o, v = plan
    with pytest.raises(InvalidInputError, match="pinned signer"):
        cli.approve_plan(
            draft, operator_pin=o, observer_pin=v, key=observer, approved_at=NOW.isoformat()
        )


def test_changed_draft_and_swapped_public_pin_rejected(plan):
    draft, operator, _, o, v = plan
    bad = deepcopy(draft)
    bad["manifest"]["plan"][0]["wire_sha256"] = "f" * 64
    with pytest.raises(InvalidInputError, match="frozen"):
        cli.approve_plan(
            bad, operator_pin=o, observer_pin=v, key=operator, approved_at=NOW.isoformat()
        )
    with pytest.raises(InvalidInputError):
        cli.approve_plan(
            draft, operator_pin=v, observer_pin=o, key=operator, approved_at=NOW.isoformat()
        )


def test_independent_owner_attestation_and_release_bind_exact_proofs(plan):
    approved = approve(plan)
    _, operator, observer, o, v = plan
    proof = {name: str(i + 1) * 64 for i, name in enumerate(cli.PROOF_NAMES)}
    stmt = cli.owner_statement(
        approved,
        operator_pin=o,
        observer_pin=v,
        owner_identity="e" * 64,
        proof_hashes=proof,
        observed_at=(NOW + timedelta(minutes=1)).isoformat(),
    )
    attestation = cli._sign(observer, stmt, v)
    release = cli.release_statement(
        approved,
        attestation,
        operator_pin=o,
        observer_pin=v,
        proof_hashes=proof,
        released_at=(NOW + timedelta(minutes=2)).isoformat(),
    )
    assert (
        release["schema"] == direct.OFFLINE_RELEASE
        and release["scope"] == "offline_home_quality_only"
    )
    assert release["owner_attestation_sha256"] == content_hash(attestation)
    assert release["case_count"] == 110 and release["target_bps"] == 9500
    signed = cli._sign(operator, release, o)
    direct._signed(signed, o, release)
    wrong = dict(proof)
    wrong[cli.PROOF_NAMES[0]] = "f" * 64
    with pytest.raises(InvalidInputError):
        cli.release_statement(
            approved,
            attestation,
            operator_pin=o,
            observer_pin=v,
            proof_hashes=wrong,
            released_at=(NOW + timedelta(minutes=2)).isoformat(),
        )
    with pytest.raises(InvalidInputError, match="predates"):
        cli.release_statement(
            approved,
            attestation,
            operator_pin=o,
            observer_pin=v,
            proof_hashes=proof,
            released_at=NOW.isoformat(),
        )


def test_observer_cannot_use_operator_key(plan):
    approved = approve(plan)
    _, operator, _, o, v = plan
    stmt = cli.owner_statement(
        approved,
        operator_pin=o,
        observer_pin=v,
        owner_identity="e" * 64,
        proof_hashes={name: str(i + 1) * 64 for i, name in enumerate(cli.PROOF_NAMES)},
        observed_at=(NOW + timedelta(minutes=1)).isoformat(),
    )
    with pytest.raises(InvalidInputError, match="pinned signer"):
        cli._sign(operator, stmt, v)


def test_proof_files_must_have_distinct_content(tmp_path):
    paths = {}
    for name in cli.PROOF_NAMES:
        p = tmp_path / name
        p.write_text("same fixture")
        paths[name] = p.resolve()
    with pytest.raises(InvalidInputError, match="distinct"):
        cli._proof_hashes(paths)
    for i, p in enumerate(paths.values()):
        p.write_text(f"distinct fixture {i}")
    assert len(cli._proof_hashes(paths)) == 4


def test_exclusive_public_output_refuses_overwrite(tmp_path):
    p = (tmp_path / "public.json").resolve()
    cli._publish(p, {"public": "fixture"})
    with pytest.raises(FileExistsError):
        cli._publish(p, {"different": True})
    assert p.read_text().strip() == '{"public":"fixture"}'


def test_noninteractive_confirmation_refuses(monkeypatch):
    monkeypatch.setattr(cli.os, "isatty", lambda _: False)
    user_input = Mock()
    monkeypatch.setattr("builtins.input", user_input)
    with pytest.raises(InvalidInputError, match="interactive"):
        cli._confirm("APPROVE PLAN", "a" * 64)
    user_input.assert_not_called()


def test_create_key_never_generates_without_explicit_confirmation(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_private_directory", lambda *args, **kwargs: None)

    def reject(*args):
        raise InvalidInputError("fixture declined")

    monkeypatch.setattr(cli, "_confirm", reject)
    generated = Mock()
    monkeypatch.setattr(cli.Ed25519PrivateKey, "generate", generated)
    args = SimpleNamespace(
        command="create-key",
        key=tmp_path / "key.pem",
        public_output=tmp_path / "key.pub",
        role="operator",
        windows_directory_acl_reviewed=True,
    )
    with pytest.raises(InvalidInputError, match="declined"):
        cli.run(args)
    generated.assert_not_called()
    assert not args.key.exists() and not args.public_output.exists()


def test_plan_approval_prompt_happens_before_any_private_access(plan, monkeypatch, tmp_path):
    draft, _, _, o, v = plan
    path = (tmp_path / "draft.json").resolve()
    cli._publish(path, draft)

    def reject(*args):
        raise InvalidInputError("fixture declined")

    monkeypatch.setattr(cli, "_confirm", reject)
    private = Mock()
    monkeypatch.setattr(cli, "_load_key", private)
    with pytest.raises(InvalidInputError, match="declined"):
        cli.run(
            SimpleNamespace(
                command="approve-plan",
                operator_pin=o,
                observer_pin=v,
                draft=path,
                key=Path("unused"),
                windows_directory_acl_reviewed=True,
                output=tmp_path / "approved.json",
            )
        )
    private.assert_not_called()
