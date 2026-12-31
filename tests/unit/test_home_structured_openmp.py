"""Synthetic versioned OpenMP proof controls; no actual process or socket."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation import home_structured_formal_plan as f
from potbot.evaluation import home_structured_native_receipts as r
from potbot.evaluation import home_structured_observer_collect as c
from potbot.evaluation import home_structured_openmp as o
from tests.unit.test_home_structured_observer_collect import proof_records, table
from tests.unit.test_home_structured_observer_collect import synthetic_http as synthetic_http


def packet(tmp_path):
    m, _, p, _ = proof_records(tmp_path)
    m["profile"]["schema"] = f.PROFILE_OPENMP
    b = m["profile"]["base_native_profile"]
    own = p["native_owner_observation"]
    actual = own["actual_profile_records"]
    deps = actual["loaded_dependencies"]["modules"]
    deps.append(
        {
            "name": "libomp.dll",
            "path_sha256": "a" * 64,
            "file_sha256": o.LIBOMP_SHA256,
            "file_bytes": 123,
        }
    )
    env = actual["child_environment"]
    env.update(
        schema=o.ENV,
        runtime_additions={
            "kmp_blocktime_value_sha256": o.BLOCKTIME_SHA256,
            "libomp_sha256": o.LIBOMP_SHA256,
            "registration_rule": o.RULE,
        },
    )
    b["runtime"]["environment_sha256"] = content_hash(env)
    b["runtime"]["dependency_manifest_sha256"] = content_hash(actual["loaded_dependencies"])
    own["actual_environment_sha256"] = b["runtime"]["environment_sha256"]
    p["artifact_verification"]["actual_loaded_dependency_manifest_sha256"] = b["runtime"][
        "dependency_manifest_sha256"
    ]
    d = own["descriptor"]
    d["schema"] = r.PROCESS_OPENMP
    d["runtime_sha256"] = content_hash(b["runtime"])
    key = o._key(d["pid"])
    w = {
        "schema": o.WITNESS,
        "source": o.SOURCE,
        "pid": d["pid"],
        "creation_ticks": d["creation_ticks"],
        "stable_environment_sha256": content_hash(env),
        "initial_suspended_exact": True,
        "initial_keys": list(o.NAMES),
        "initial_value_hashes": {x["name"]: x["value_sha256"] for x in env["observed_entries"]},
        "effective_exact": True,
        "effective_keys": sorted((*o.NAMES, "KMP_BLOCKTIME", key)),
        "registration_key": key,
        "registration_value_sha256": "b" * 64,
        "registration_shape_valid": True,
        "registration_exact_loaded_module_sha256": o.LIBOMP_SHA256,
        "registration_pointer_inside_exact_writable_image": True,
        "registration_four_byte_flag_equal": True,
        "blocktime_value_sha256": o.BLOCKTIME_SHA256,
    }
    own["runtime_environment_witness"] = w
    d["runtime_environment_witness_sha256"] = content_hash(w)
    p["schema"] = o.PROOFS_V2
    p["transport_verification"]["owner_identity_sha256"] = r.process_identity(m["profile"], d)
    return m, p


def envelope(p):
    return {
        "statement": {
            "owner_identity_sha256": p["transport_verification"]["owner_identity_sha256"],
            **{k + "_sha256": content_hash(v) for k, v in p.items() if k != "schema"},
        },
        "proof": {},
    }


def test_exact_new_profile_separately_bound(tmp_path):
    m, p = packet(tmp_path)
    assert f.structured_native_profile(m["profile"])["schema"] == f.PROFILE_OPENMP
    d, _ = c.validate_actual_proofs(m, envelope(p), p)
    assert d["schema"] == r.PROCESS_OPENMP
    assert d["runtime_environment_witness_sha256"] == content_hash(
        p["native_owner_observation"]["runtime_environment_witness"]
    )
    for other in (c.PROOFS, "provisional"):
        p["schema"] = other
        with pytest.raises(InvalidInputError):
            c.validate_actual_proofs(m, envelope(p), p)


@pytest.mark.parametrize(
    "change",
    [
        "unknown",
        "wrong_pid",
        "birth",
        "bad_flag",
        "bad_region",
        "wrong_lib",
        "bad_blocktime",
        "initial_missing",
        "raw_value",
        "wrong_registration",
        "initial_hash",
    ],
)
def test_invalid_runtime_observation_rejected(tmp_path, change):
    m, p = packet(tmp_path)
    own = p["native_owner_observation"]
    w = own["runtime_environment_witness"]
    d = own["descriptor"]
    mutations = {
        "unknown": {"effective_keys": w["effective_keys"] + ["OTHER"]},
        "wrong_pid": {"pid": 100},
        "birth": {"creation_ticks": 1},
        "bad_flag": {"registration_four_byte_flag_equal": False},
        "bad_region": {"registration_pointer_inside_exact_writable_image": False},
        "wrong_lib": {"registration_exact_loaded_module_sha256": "c" * 64},
        "bad_blocktime": {"blocktime_value_sha256": "d" * 64},
        "initial_missing": {"initial_suspended_exact": False},
        "raw_value": {"registration_value": "private"},
        "wrong_registration": {"registration_key": "__KMP_REGISTERED_LIB_100"},
        "initial_hash": {"initial_value_hashes": {**w["initial_value_hashes"], "PATH": "f" * 64}},
    }
    w.update(mutations[change])
    # Rehash all asserted links to ensure rejection is semantic, not merely integrity mismatch.
    d["runtime_environment_witness_sha256"] = content_hash(w)
    p["transport_verification"]["owner_identity_sha256"] = r.process_identity(m["profile"], d)
    with pytest.raises(InvalidInputError):
        c.validate_actual_proofs(m, envelope(p), p)


def test_v1_remains_five_only(tmp_path):
    m, p = packet(tmp_path)
    m["profile"]["schema"] = f.PROFILE
    p["schema"] = c.PROOFS
    with pytest.raises(InvalidInputError):
        c.validate_actual_proofs(m, envelope(p), p)


def test_effective_exact_environment_and_registration():
    values = {k: "initial" for k in o.NAMES}
    expected = {k: o._sha(v) for k, v in values.items()}
    key = o._key(42)
    with_runtime = {**values, "KMP_BLOCKTIME": "200", key: "1000-CAFE0123-libomp.dll"}
    assert o.parse_registration(o.validate_effective_environment(with_runtime, expected, 42)) == (
        4096,
        0xCAFE0123,
    )
    for change in (
        {"KMP_BLOCKTIME": "201"},
        {"OTHER": "secret"},
        {"path": "initial"},
        {"PATH": "bad"},
        {o._key(43): "different"},
    ):
        with pytest.raises(InvalidInputError):
            o.validate_effective_environment({**with_runtime, **change}, expected, 42)
    for invalid in (
        "1001-CAFE0123-libomp.dll",
        "1000-CAFE0123-other.dll",
        "1000-BEEF0123-libomp.dll",
    ):
        with pytest.raises(InvalidInputError):
            o.parse_registration(invalid)


def test_socket_witness_must_bind_environment(tmp_path):
    m, p = packet(tmp_path)
    d = p["native_owner_observation"]["descriptor"]
    now = datetime.now(UTC)
    kwargs = dict(
        client=["127.0.0.1", 23456],
        server=["127.0.0.1", 11457],
        route="/tokenize",
        wire_json="{}",
        connection_nonce="a" * 64,
        observed_at=now.isoformat(),
    )
    with pytest.raises(InvalidInputError):
        r.capture_socket_witness(m["profile"], d, table(), **kwargs)
    witness = r.capture_socket_witness(
        m["profile"],
        d,
        table(),
        environment_witness_sha256=d["runtime_environment_witness_sha256"],
        **kwargs,
    )
    assert witness["schema"] == r.SOCKET_OPENMP
    r._socket(
        witness,
        m["profile"],
        d,
        r.process_identity(m["profile"], d),
        "/tokenize",
        "{}",
        now - timedelta(seconds=1),
        now + timedelta(seconds=1),
        set(),
    )
    witness["runtime_environment_witness_sha256"] = "f" * 64
    with pytest.raises(InvalidInputError):
        r._socket(
            witness,
            m["profile"],
            d,
            r.process_identity(m["profile"], d),
            "/tokenize",
            "{}",
            now - timedelta(seconds=1),
            now + timedelta(seconds=1),
            set(),
        )


@pytest.mark.parametrize("fail_at", [0, 1, 2, None])
def test_same_socket_live_recheck_before_and_after_send(
    tmp_path, synthetic_http, monkeypatch, fail_at
):
    old, sock = synthetic_http
    m, p = packet(tmp_path)
    own = p["native_owner_observation"]
    d = own["descriptor"]
    calls = []

    def recheck(*args):
        calls.append(1)
        if fail_at is not None and len(calls) == fail_at + 1:
            raise InvalidInputError("synthetic environment changed")
        return d["runtime_environment_witness_sha256"]

    monkeypatch.setattr(o, "recheck_live", recheck)
    http = c.ObserverHTTP(
        m["profile"],
        d,
        old.binary,
        approved_completion_wire_hashes=old.approved,
        runtime_environment=own,
    )
    if fail_at is not None:
        with pytest.raises(InvalidInputError):
            http.request("/v1/chat/completions", "{}", before_send=lambda _: None)
        assert http.failed and len(sock.sent) == (1 if fail_at == 2 else 0)
    else:
        _, witness = http.request("/v1/chat/completions", "{}", before_send=lambda _: None)
        assert len(calls) == 3 and len(sock.sent) == 1
        assert (
            witness["runtime_environment_witness_sha256"] == d["runtime_environment_witness_sha256"]
        )
