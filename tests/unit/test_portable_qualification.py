import base64
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.agentic_model_bench import RoutingTargets
from potbot.evaluation.portable_qualification import (
    PAIR_SCHEMA,
    SOURCE_SCHEMA,
    TRUST_SCHEMA,
    deployment_from_document,
    observation_message,
    quality_scope,
    verify_portable_quality,
)
from potbot.evaluation.routing_probes import sample_size
from potbot.models.registry import DeploymentSpec
from potbot.security.public import public_identity_descriptor

NOW = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)


def signed(key, statement):
    identity = public_identity_descriptor(key.public_key().public_bytes_raw())
    proof = {
        "identity": identity,
        "signature": base64.b64encode(key.sign(observation_message(statement).encode())).decode(),
    }
    return {"statement": statement, "proof": proof}


@pytest.fixture
def fixture():
    source = DeploymentSpec(
        canonical_model="fixture",
        weights_digest="a" * 64,
        backend="llama",
        backend_version="1",
        quantization="Q5",
        tokenizer_revision="b" * 40,
        chat_template_digest="c" * 64,
        output_adapter="json",
        tool_protocol="none",
        usable_context_tokens=2048,
        max_output_tokens=256,
        prompt_versions=(("evaluation", "v1"),),
        roles=("evaluation",),
        response_schemas=("json",),
    )
    target = replace(
        source,
        backend="other",
        backend_version="2",
        resource_profile_json='{"memory_bytes":10,"load_ms":2,"device":"gpu","measurement":"measured"}',
    )
    scope = quality_scope(
        source,
        workspace_id=UUID(int=1),
        role="evaluation",
        difficulty="simple",
        suite_sha256="d" * 64,
        grader_sha256="e" * 64,
        sampling_sha256="f" * 64,
        output_limit=128,
        response_schema="json",
    )
    a, b = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    n = sample_size(RoutingTargets().target("simple"))
    trust = {
        "schema": TRUST_SCHEMA,
        "scope": scope,
        "source_deployment_sha256": source.fingerprint,
        "target_deployment_sha256": target.fingerprint,
        "source_runtime_sha256": "0" * 64,
        "target_runtime_sha256": "1" * 64,
        "assessor_signer_sha256": public_identity_descriptor(a.public_key().public_bytes_raw())[
            "signer_hash"
        ],
        "equivalence_signer_sha256": public_identity_descriptor(b.public_key().public_bytes_raw())[
            "signer_hash"
        ],
        "source_case_ids": [content_hash(["source", i]) for i in range(n)],
        "equivalence_case_ids": [content_hash(["pair", i]) for i in range(24)],
    }
    return source, target, trust, a, b


def observations(fixture, *, source_failures=0, pair_failure=False, stale=False):
    source, target, trust, a, b = fixture
    full = signed(
        a,
        {
            "schema": SOURCE_SCHEMA,
            "trust_sha256": content_hash(trust),
            "deployment_sha256": source.fingerprint,
            "runtime_sha256": trust["source_runtime_sha256"],
            "completed_at": (NOW - timedelta(days=91 if stale else 2)).isoformat(),
            "rows": [
                {"case_sha256": case, "passed": i >= source_failures}
                for i, case in enumerate(trust["source_case_ids"])
            ],
        },
    )
    pair = signed(
        b,
        {
            "schema": PAIR_SCHEMA,
            "trust_sha256": content_hash(trust),
            "source_observation_sha256": content_hash(full),
            "source_deployment_sha256": source.fingerprint,
            "target_deployment_sha256": target.fingerprint,
            "source_runtime_sha256": trust["source_runtime_sha256"],
            "target_runtime_sha256": trust["target_runtime_sha256"],
            "completed_at": (NOW - timedelta(days=1)).isoformat(),
            "rows": [
                {
                    "case_sha256": case,
                    "source_passed": True,
                    "target_passed": not (pair_failure and i == 0),
                }
                for i, case in enumerate(trust["equivalence_case_ids"])
            ],
        },
    )
    return full, pair


def report(fixture, **kw):
    return verify_portable_quality(*fixture[:3], *observations(fixture, **kw), now=NOW)


def test_independent_paired_quality_transfers_no_runtime_grants(fixture):
    result = report(fixture)
    assert result["source_total"] == 563
    assert result["source_lower_95"] >= 0.99
    assert result["pair_both_passed"] == 24
    assert result["portable_quality_evidence"] is True
    assert not result["target_deployment_qualified"]
    assert not result["dispatch_granted"] and not result["resource_measurements_transferred"]


def test_source_failure_threshold_and_paired_disagreement_do_not_transfer(fixture):
    assert not report(fixture, source_failures=5)["portable_quality_evidence"]
    assert not report(fixture, pair_failure=True)["portable_quality_evidence"]


def test_stale_source_rejected(fixture):
    with pytest.raises(InvalidInputError):
        report(fixture, stale=True)


@pytest.mark.parametrize(
    "field,value",
    [("weights_digest", "9" * 64), ("quantization", "Q4"), ("chat_template_digest", "8" * 64)],
)
def test_changed_model_configuration_does_not_transfer(fixture, field, value):
    source, target, trust, _, _ = fixture
    with pytest.raises(InvalidInputError, match="configuration differs"):
        verify_portable_quality(
            source, replace(target, **{field: value}), trust, *observations(fixture), now=NOW
        )


def test_replaying_other_runner_or_tampering_with_row_fails(fixture):
    full, pair = observations(fixture)
    bad = deepcopy(pair)
    bad["statement"]["rows"][0]["target_passed"] = False
    with pytest.raises(InvalidInputError):
        verify_portable_quality(*fixture[:3], full, bad, now=NOW)
    bad = deepcopy(full)
    bad["statement"]["deployment_sha256"] = "9" * 64
    with pytest.raises(InvalidInputError):
        verify_portable_quality(*fixture[:3], bad, pair, now=NOW)


def test_reused_cases_or_signer_rejected(fixture):
    for overlap in (True, False):
        changed = deepcopy(fixture[2])
        if overlap:
            changed["equivalence_case_ids"][0] = changed["source_case_ids"][0]
        else:
            changed["equivalence_signer_sha256"] = changed["assessor_signer_sha256"]
        with pytest.raises(InvalidInputError):
            verify_portable_quality(*fixture[:2], changed, *observations(fixture), now=NOW)


def test_short_source_cannot_cherry_pick(fixture):
    modified = deepcopy(fixture[2])
    modified["source_case_ids"].pop()
    with pytest.raises(InvalidInputError):
        verify_portable_quality(*fixture[:2], modified, *observations(fixture), now=NOW)


def test_deployment_document_roundtrip(fixture):
    source = fixture[0]
    assert deployment_from_document(source.to_dict()).fingerprint == source.fingerprint
    bad = source.to_dict()
    bad["extra"] = "dont ignore"
    with pytest.raises(InvalidInputError):
        deployment_from_document(bad)


def test_cli_verifies_signed_bundle_without_writing_service_configuration(
    fixture, tmp_path, monkeypatch, capsys
):
    import json

    from potbot.evaluation.portable_qualification import main

    full, pair = observations(fixture)
    source, target, trust, *_ = fixture
    paths = []
    for name, packet in zip(
        ("source", "target", "trust", "quality", "equivalence"),
        (source.to_dict(), target.to_dict(), trust, full, pair),
        strict=True,
    ):
        path = tmp_path / (name + ".json")
        path.write_text(json.dumps(packet), encoding="utf-8")
        paths.append(str(path))
    monkeypatch.setattr("sys.argv", ["portable_qualification", *paths])
    assert main() == 0
    returned = json.loads(capsys.readouterr().out)
    assert returned["portable_quality_evidence"] and not returned["dispatch_granted"]
