"""All key material here is ephemeral synthetic test-only, never enrolled."""

from __future__ import annotations

import copy
from datetime import timedelta

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from potbot.domain.errors import InvalidInputError
from potbot.evaluation import home_structured_formal_plan as f
from potbot.evaluation import home_structured_signing as s
from potbot.evaluation.home_direct_signing import _key_descriptor
from tests.unit.test_home_structured_formal_plan import NOW, fixtures, plan
from tests.unit.test_home_structured_observer_collect import profile, proof_records


@pytest.fixture
def inputs(tmp_path):
    data = (profile(), *fixtures()[1:])
    m, _ = plan(data)
    _, _, proofs, _ = proof_records(tmp_path)
    owner, observer = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    a, b = _key_descriptor(owner), _key_descriptor(observer)
    trust = s.registered_scope(
        m,
        owner_public=a,
        observer_public=b,
        owner_pin=a["signer_hash"],
        observer_pin=b["signer_hash"],
        registered_at=(NOW - timedelta(minutes=2)).isoformat(),
        now=NOW,
    )
    return m, data, proofs, owner, observer, trust


def attested(inputs):
    m, _, p, _, obs, trust = inputs
    statement = s.observation_statement(
        m, trust, p, (NOW - timedelta(minutes=1)).isoformat(), now=NOW
    )
    return s.sign_reviewed(obs, statement, trust["registered_observer_signer_sha256"])


def test_real_crypto_synthetic_scope_exact(inputs):
    m, data, p, owner, _, trust = inputs
    att = attested(inputs)
    rel = s.owner_release_statement(m, trust, att, p, NOW.isoformat(), now=NOW)
    env = s.sign_reviewed(owner, rel, trust["registered_owner_signer_sha256"])
    result = f.verify_predispatch_release(
        m,
        trust,
        att,
        env,
        mapping_rows=data[1],
        sealed_references=data[2],
        validation_records=data[3],
        adapter_audit=data[4],
        now=NOW,
    )
    assert result["signed_predispatch_bindings_verified"]
    assert not result["offline_quality_verified"] and not result["dispatch_authority_granted"]


@pytest.mark.parametrize("mode", ["same", "wrong_pin", "synthetic", "wrong_manifest", "stale"])
def test_independently_registered_scope_mismatch(inputs, mode):
    m, _, _, owner, observer, t = inputs
    a, b = _key_descriptor(owner), _key_descriptor(observer)
    if mode == "same":
        with pytest.raises(InvalidInputError, match="independent"):
            s.registered_scope(
                m,
                owner_public=a,
                observer_public=a,
                owner_pin=a["signer_hash"],
                observer_pin=a["signer_hash"],
                registered_at=NOW.isoformat(),
                now=NOW,
            )
        return
    if mode == "synthetic":
        t["evidence_kind"] = "synthetic_test"
    if mode == "wrong_manifest":
        t["manifest_sha256"] = "f" * 64
    if mode == "stale":
        t["registered_at"] = (NOW - timedelta(days=31)).isoformat()
    with pytest.raises(InvalidInputError):
        s.checked_trust(
            m,
            t,
            b["signer_hash"] if mode == "wrong_pin" else a["signer_hash"],
            b["signer_hash"],
            now=NOW,
        )


@pytest.mark.parametrize("mode", ["static", "unknown_env", "early", "future", "wrong_owner"])
def test_reject_provisional_or_mismatched_observation(inputs, mode):
    m, _, p, _, _, t = inputs
    at = (NOW - timedelta(minutes=1)).isoformat()
    if mode == "static":
        p["schema"] = "provisional"
    if mode == "unknown_env":
        p["native_owner_observation"]["explicit_child_environment_verified"] = False
    if mode == "early":
        at = (NOW - timedelta(minutes=3)).isoformat()
    if mode == "future":
        at = (NOW + timedelta(minutes=1)).isoformat()
    if mode == "wrong_owner":
        p["transport_verification"]["owner_identity_sha256"] = "e" * 64
    with pytest.raises(InvalidInputError):
        s.observation_statement(m, t, p, at, now=NOW)


@pytest.mark.parametrize(
    "mode", ["wrong_key", "changed_proof", "changed_attestation", "early_release"]
)
def test_wrong_signer_or_release(inputs, mode):
    m, _, p, owner, observer, trust = inputs
    att = attested(inputs)
    if mode == "wrong_key":
        with pytest.raises(InvalidInputError, match="key differs"):
            s.sign_reviewed(owner, att["statement"], trust["registered_observer_signer_sha256"])
        return
    if mode == "changed_proof":
        p["native_owner_observation"]["native_log_identity_sha256"] = "e" * 64
    if mode == "changed_attestation":
        att["statement"]["observed_at"] = NOW.isoformat()
    at = (NOW - timedelta(minutes=3)).isoformat() if mode == "early_release" else NOW.isoformat()
    with pytest.raises(InvalidInputError):
        s.owner_release_statement(m, trust, att, p, at, now=NOW)


def test_private_manifest_must_rederive(inputs):
    m, data, _, _, _, _ = inputs
    bad = copy.deepcopy(data[2])
    bad[0]["expected_state"] = "conflicting"
    with pytest.raises(InvalidInputError):
        f.verify_private_manifest(
            m,
            mapping_rows=data[1],
            sealed_references=bad,
            validation_records=data[3],
            adapter_audit=data[4],
        )


def test_confirmation_precedes_private_key_loading(inputs, tmp_path, monkeypatch):
    m, _, p, owner, observer, trust = inputs
    # Use current time for CLI chronology; this fixture only confirms order.
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    trust["registered_at"] = (now - timedelta(minutes=1)).isoformat()
    files = {"manifest": m, "registered-trust": trust, "runtime-proofs": p}
    from potbot.evaluation.home_direct_signing import _publish

    paths = {}
    for name, data in files.items():
        paths[name] = tmp_path / (name + ".json")
        _publish(paths[name], data)
    args = s._parser().parse_args(
        [
            "attest-runtime",
            "--manifest",
            str(paths["manifest"]),
            "--registered-trust",
            str(paths["registered-trust"]),
            "--runtime-proofs",
            str(paths["runtime-proofs"]),
            "--owner-pin",
            _key_descriptor(owner)["signer_hash"],
            "--observer-pin",
            _key_descriptor(observer)["signer_hash"],
            "--key",
            str(tmp_path / "never-read.pem"),
            "--output",
            str(tmp_path / "never-written.json"),
            "--observed-at",
            now.isoformat(),
            "--reviewed-private-acl",
        ]
    )
    monkeypatch.setattr(s, "_private_directory", lambda *a, **kw: None)

    def denied(*args):
        raise InvalidInputError("confirmation refused")

    monkeypatch.setattr(s, "_confirm", denied)
    monkeypatch.setattr(
        s, "_load_key", lambda *a, **kw: pytest.fail("key loaded before confirmation")
    )
    with pytest.raises(InvalidInputError, match="confirmation refused"):
        s.run(args)
    assert not args.output.exists()
