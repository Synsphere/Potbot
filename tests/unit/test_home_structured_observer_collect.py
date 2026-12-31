"""Synthetic HTTP/socket and observed-proof controls; no actual server or key."""

from __future__ import annotations

import io
import json
import socket
import struct
from contextlib import contextmanager

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import home_direct_qualification as native
from potbot.evaluation import home_structured_formal_plan as f
from potbot.evaluation import home_structured_native_receipts as r
from potbot.evaluation import home_structured_observer_collect as c
from potbot.evaluation.routing_resources import ProbeDeferred
from tests.unit.test_home_direct_qualification import pure_profile


def profile_records(p):
    return {
        "loaded_dependencies": {
            "source": "independent_owner_bound_runtime",
            "modules": [
                {
                    "name": "fixture.dll",
                    "path_sha256": "1" * 64,
                    "file_sha256": "2" * 64,
                    "file_bytes": 100,
                }
            ],
        },
        "child_environment": {
            "source": "independent_owner_bound_runtime",
            "explicit_allowlist_names": sorted(c.SAFE_CHILD_ENV_NAMES),
            "observed_entries": [
                {"name": name, "value_sha256": "3" * 64} for name in sorted(c.SAFE_CHILD_ENV_NAMES)
            ],
        },
        "renderer": {
            "source": "independent_owner_bound_runtime",
            "tokenizer_sha256": p["model"]["tokenizer_sha256"],
            "template_sha256": p["model"]["chat_template_sha256"],
            "structured_suffix_sha256": f.SUFFIX_SHA,
            "template_kwargs": p["generation"]["template_kwargs"],
            "reasoning_format": "none",
        },
        "device": {
            "source": "independent_owner_bound_runtime",
            "gpu_index": 0,
            "gpu_uuid_sha256": "4" * 64,
            "driver_version": "synthetic",
            "gpu_layers": 16,
            "context_tokens": 4096,
            "threads": 2,
            "observed_offload_trace_sha256": "5" * 64,
        },
    }


def profile():
    p = pure_profile()
    rec = profile_records(p)
    for key, pin in (
        ("loaded_dependencies", "dependency_manifest_sha256"),
        ("child_environment", "environment_sha256"),
        ("renderer", "rendering_sha256"),
        ("device", "device_configuration_sha256"),
    ):
        p["runtime"][pin] = content_hash(rec[key])
    return {"schema": f.PROFILE, "base_native_profile": p, "system_suffix_sha256": f.SUFFIX_SHA}


def descriptor():
    p = profile()["base_native_profile"]
    return {
        "schema": r.PROCESS,
        "pid": 321,
        "creation_ticks": 12345,
        "binary_sha256": p["runtime"]["binary_sha256"],
        "launch_sha256": p["runtime"]["launch_sha256"],
        "runtime_sha256": content_hash(p["runtime"]),
        "gguf_sha256": p["model"]["gguf_sha256"],
        "tokenizer_sha256": p["model"]["tokenizer_sha256"],
        "template_sha256": p["model"]["chat_template_sha256"],
    }


def table(pid=321, extra=False):
    ip = struct.unpack("<I", socket.inet_aton("127.0.0.1"))[0]

    def row(port, owner):
        return struct.pack("<6I", 5, ip, socket.htons(11457), ip, socket.htons(port), owner)

    return (
        struct.pack("<I", 2 if extra else 1) + row(23456, pid) + (row(23457, pid) if extra else b"")
    )


class FakeSocket:
    def __init__(self, response):
        self.stream = io.BytesIO(response)
        self.sent = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def settimeout(self, value):
        pass

    def bind(self, endpoint):
        assert endpoint == ("127.0.0.1", 0)

    def connect(self, endpoint):
        assert endpoint == ("127.0.0.1", 11457)

    def getsockname(self):
        return ("127.0.0.1", 23456)

    def getpeername(self):
        return ("127.0.0.1", 11457)

    def sendall(self, data):
        self.sent.append(data)

    def recv_into(self, b):
        data = self.stream.read(len(b))
        b[: len(data)] = data
        return len(data)


@pytest.fixture
def synthetic_http(tmp_path, monkeypatch):
    binary = tmp_path / "fixture.exe"
    binary.write_bytes(b"not a binary")

    @contextmanager
    def actual_process(pid):
        assert pid == 321
        yield 12345, binary, lambda: True

    response = b'HTTP/1.1 200 OK\r\nContent-Length: 14\r\nContent-Type: application/json\r\n\r\n{"tokens":[1]}'
    sock = FakeSocket(response)
    # This is entirely in-memory: no real process, network or model.
    monkeypatch.setattr(c.sys, "platform", "win32")
    monkeypatch.setattr(c, "_process", actual_process)
    monkeypatch.setattr(c, "_digest", lambda _: descriptor()["binary_sha256"])
    monkeypatch.setattr(c, "_tcp_table", table)
    monkeypatch.setattr(c.socket, "socket", lambda *args: sock)
    return c.ObserverHTTP(
        profile(),
        descriptor(),
        binary,
        approved_completion_wire_hashes=frozenset((native._sha_bytes(b"{}"),)),
    ), sock


def test_same_verified_socket_before_send(synthetic_http):
    http, sock = synthetic_http
    checked = []

    def before(witness):
        assert not sock.sent
        checked.append(witness)

    raw, witness = http.request("/v1/chat/completions", "{}", before_send=before)
    assert raw == '{"tokens":[1]}' and checked == [witness]
    assert len(sock.sent) == 1 and sock.sent[0].endswith(b"\r\n\r\n{}") and sock.closed
    assert witness["request_body_sha256"] == native._sha_bytes(b"{}")
    with pytest.raises(InvalidInputError, match="repeated"):
        http.request("/v1/chat/completions", "{}", before_send=before)
    assert len(sock.sent) == 1


@pytest.mark.parametrize(
    "mode", ["wrong_pid", "other_client", "callback", "changed_owner", "missing_callback"]
)
def test_never_send_or_retry_if_owner_unverified(synthetic_http, monkeypatch, mode):
    http, sock = synthetic_http
    if mode == "wrong_pid":
        monkeypatch.setattr(c, "_tcp_table", lambda: table(999))
    elif mode == "other_client":
        monkeypatch.setattr(c, "_tcp_table", lambda: table(extra=True))
    elif mode == "changed_owner":
        values = iter((table(), table(999)))
        monkeypatch.setattr(c, "_tcp_table", lambda: next(values))

    def before(_):
        if mode == "callback":
            raise OSError("synthetic durable write failure")

    with pytest.raises((InvalidInputError, OSError, ProbeDeferred)):
        http.request(
            "/v1/chat/completions", "{}", before_send=None if mode == "missing_callback" else before
        )
    assert not sock.sent
    if mode != "missing_callback":
        assert http.failed
        with pytest.raises(InvalidInputError):
            http.request("/v1/chat/completions", "{}", before_send=before)


def startup():
    data = [
        "llama_model_loader: tokenizer.ggml.eos_token_id u32 = 248046",
        "print_info: EOS token = 248046 '<|im_end|>'",
    ]
    data.extend(f"print_info: EOG token = {k} '{v}'" for k, v in native.PURE_EOG.items())
    return "\n".join(data)


def proof_records(tmp_path):
    m = {"profile": profile()}
    p = m["profile"]["base_native_profile"]
    d = descriptor()
    o = r.process_identity(m["profile"], d)
    log = tmp_path / "native.log"
    log.write_text(startup() + "\n", encoding="utf-8")
    proofs = {
        "schema": c.PROOFS,
        "artifact_verification": {
            "gguf_sha256": p["model"]["gguf_sha256"],
            "gguf_bytes": p["model"]["gguf_bytes"],
            "binary_sha256": p["runtime"]["binary_sha256"],
            "actual_loaded_dependency_manifest_sha256": p["runtime"]["dependency_manifest_sha256"],
        },
        "tokenizer_template_verification": {
            "tokenizer_sha256": p["model"]["tokenizer_sha256"],
            "template_sha256": p["model"]["chat_template_sha256"],
            "startup_tokenizer_trace": startup(),
            "actual_rendering_sha256": p["runtime"]["rendering_sha256"],
        },
        "transport_verification": {
            "transport": "direct_loopback_http",
            "host": "127.0.0.1",
            "port": 11457,
            "owner_identity_sha256": o,
            "exclusive_observer": True,
        },
        "native_owner_observation": {
            "descriptor": d,
            "observed_launch_descriptor": p["native_token_integrity"]["launch_descriptor"],
            "actual_environment_sha256": p["runtime"]["environment_sha256"],
            "actual_device_configuration_sha256": p["runtime"]["device_configuration_sha256"],
            "explicit_child_environment_verified": True,
            "native_log_identity_sha256": c._log_identity(log),
            "actual_profile_records": profile_records(p),
        },
    }
    att = {
        "statement": {
            "owner_identity_sha256": o,
            **{k + "_sha256": content_hash(v) for k, v in proofs.items() if k != "schema"},
        },
        "proof": {},
    }
    return m, att, proofs, log


def test_actual_proof_structure_and_log_capture_synthetic(tmp_path):
    m, a, p, log = proof_records(tmp_path)
    d, trace = c.validate_actual_proofs(m, a, p)
    assert d == descriptor() and trace == startup()
    window = c.TraceWindow(log, c._log_identity(log))
    try:
        window.mark()
        with log.open("ab") as stream:
            stream.write(b"unrelated fixture text\nactual sampler chain: fixture\n")
        assert window.sampling_trace() == "actual sampler chain: fixture"
    finally:
        window.close()


@pytest.mark.parametrize(
    "mode", ["provisional", "environment", "dependency", "tokenizer", "log", "changed_digest"]
)
def test_actual_runtime_proof_fail_closed(tmp_path, mode):
    m, a, p, _ = proof_records(tmp_path)
    if mode == "provisional":
        p["schema"] = "potbot.direct-v3-static-capture-provisional/1"
    elif mode == "environment":
        p["native_owner_observation"]["actual_environment_sha256"] = None
    elif mode == "dependency":
        p["artifact_verification"]["actual_loaded_dependency_manifest_sha256"] = None
    elif mode == "tokenizer":
        p["tokenizer_template_verification"]["startup_tokenizer_trace"] = "incomplete"
    elif mode == "log":
        p["native_owner_observation"]["native_log_identity_sha256"] = None
    elif mode == "changed_digest":
        a["statement"]["transport_verification_sha256"] = "f" * 64
    if mode != "changed_digest":
        a["statement"].update(
            {k + "_sha256": content_hash(v) for k, v in p.items() if k != "schema"}
        )
    with pytest.raises(InvalidInputError):
        c.validate_actual_proofs(m, a, p)


def test_public_release_validates_without_private_labels(tmp_path, monkeypatch):
    from tests.unit.test_home_structured_formal_plan import fixtures, plan, release_packets

    synthetic_data = fixtures()
    m, wires = plan((profile(), *synthetic_data[1:]))
    trust, attestation, owner = release_packets(m)
    # Signature-call double only, no actual registered trust or keys.
    trust["evidence_kind"] = "operator_observed_structured_runtime"
    _, actual, records, _ = proof_records(tmp_path)
    attestation["statement"].update(actual["statement"])
    attestation["statement"]["trust_sha256"] = content_hash(trust)
    owner["statement"]["trust_sha256"] = content_hash(trust)
    owner["statement"]["observer_attestation_sha256"] = content_hash(attestation)
    monkeypatch.setattr(f, "_verify", lambda *args: None)
    result, d, trace = c.validate_public_plan(m, trust, attestation, owner, list(wires), records)
    assert (
        result["signed_predispatch_bindings_verified"] and not result["dispatch_authority_granted"]
    )
    assert d == descriptor() and trace == startup()
    altered = list(wires)
    altered[0] = {**altered[0], "wire_json": altered[0]["wire_json"] + " "}
    with pytest.raises(InvalidInputError, match="wire"):
        c.validate_public_plan(m, trust, attestation, owner, altered, records)
    trust["evidence_kind"] = "synthetic_test"
    with pytest.raises(InvalidInputError):
        c.validate_public_plan(m, trust, attestation, owner, list(wires), records)


def test_collector_records_full_synthetic_run_then_final_gate_refuses_unreviewed(
    tmp_path, monkeypatch
):
    from tests.unit.test_home_direct_qualification import native_observation
    from tests.unit.test_home_structured_formal_plan import fixtures, plan, release_packets

    synthetic_data = fixtures()
    data = (profile(), *synthetic_data[1:])
    manifest, wires = plan(data)
    trust, attestation, owner = release_packets(manifest)
    trust["evidence_kind"] = "operator_observed_structured_runtime"
    _, actual, records, log = proof_records(tmp_path)
    attestation["statement"].update(actual["statement"])
    attestation["statement"]["trust_sha256"] = content_hash(trust)
    owner["statement"]["trust_sha256"] = content_hash(trust)
    owner["statement"]["observer_attestation_sha256"] = content_hash(attestation)
    # All authority and transport observations are synthetic wiring doubles.
    for module in (f, r):
        monkeypatch.setattr(module, "_verify", lambda *args: None)
    binary = tmp_path / "fake.exe"
    binary.write_bytes(b"not actual binary")
    model = tmp_path / "fake.gguf"
    model.write_bytes(b"not a model")
    monkeypatch.setattr(
        c, "_hash_file", lambda *args: profile()["base_native_profile"]["model"]["gguf_sha256"]
    )
    monkeypatch.setattr(c, "_digest", lambda *args: descriptor()["binary_sha256"])
    monkeypatch.setattr(c, "_private_directory", lambda *args, **kwargs: None)
    p = manifest["profile"]["base_native_profile"]

    class SyntheticTrace:
        def __init__(self, *a):
            pass

        def mark(self):
            pass

        def sampling_trace(self):
            return "fixture sampler chain: " + " -> ".join(native.NATIVE_EFFECTIVE_CHAIN)

        def close(self):
            pass

    class SyntheticHTTP:
        def __init__(self, prof, desc, binary, *, approved_completion_wire_hashes):
            self.prof, self.desc, self.approved = prof, desc, approved_completion_wire_hashes
            self.counter = 0
            self.prompt = ""
            self.content = ""

        def request(self, route, wire, *, before_send=None):
            req = json.loads(wire)
            port = 30000 + self.counter
            self.counter += 1
            ip = struct.unpack("<I", socket.inet_aton("127.0.0.1"))[0]
            row = struct.pack("<6I", 5, ip, socket.htons(11457), ip, socket.htons(port), 321)
            witness = r.capture_socket_witness(
                self.prof,
                self.desc,
                struct.pack("<I", 1) + row,
                client=["127.0.0.1", port],
                server=["127.0.0.1", 11457],
                route=route,
                wire_json=wire,
                connection_nonce=content_hash({"synthetic-connection": self.counter}),
                observed_at=c._now(),
            )
            if route == "/apply-template":
                self.prompt = (
                    req["messages"][0]["content"]
                    + "\n"
                    + req["messages"][1]["content"]
                    + native.PURE_GENERATION_PROMPT
                )
                reply = {"prompt": self.prompt}
            elif route == "/tokenize":
                reply = {"tokens": [1, 2, 3]}
            elif route == "/v1/chat/completions":
                assert native._sha_bytes(wire.encode()) in self.approved and before_send is not None
                before_send(witness)
                projection = json.loads(req["messages"][1]["content"].split("\n", 1)[1])["context"][
                    "controller_verified_receipt_projection"
                ]
                self.content = canonical_json(
                    {"state": projection["state"], "answer": "Synthetic fixture answer."}
                )
                sample = native_observation(p, req)
                settings = json.loads(sample["raw_settings_json"])
                settings["generation_prompt"] = native.PURE_GENERATION_PROMPT
                reply = {
                    "model": p["model"]["id"],
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": self.content},
                        }
                    ],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                    "__verbose": {
                        "generation_settings": settings,
                        "content": self.content,
                        "prompt": self.prompt,
                        "stop_type": "eos",
                        "stop": True,
                        "stopping_word": "",
                        "truncated": False,
                        "tokens": [42, native.PURE_EOS_ID],
                        "tokens_predicted": 2,
                    },
                }
            else:
                assert route == "/detokenize"
                reply = {
                    "content": self.content
                    + (native.PURE_EOS_PIECE if len(req["tokens"]) == 2 else "")
                }
            return canonical_json(reply), witness

    monkeypatch.setattr(c, "ObserverHTTP", SyntheticHTTP)
    monkeypatch.setattr(c, "TraceWindow", SyntheticTrace)
    output = tmp_path / "collector-evidence"
    result = c.collect_approved_plan(
        manifest,
        trust,
        attestation,
        owner,
        list(wires),
        records,
        binary=binary,
        gguf=model,
        native_log=log,
        output=output,
        signer=lambda statement: {"statement": statement, "proof": {}},
        windows_acl_reviewed=False,
    )
    assert result["settled"] == 110 and not result["offline_quality_verified"]
    observations = [json.loads((output / f"attempt-{i:03}.json").read_text()) for i in range(110)]
    events = [json.loads(line) for line in (output / "journal.jsonl").read_text().splitlines()]
    assert len(events) == 220
    end = json.loads((output / "run-end.json").read_text())
    final = r.verify_structured_native_run(
        manifest,
        trust,
        attestation,
        owner,
        observations,
        mapping_rows=data[1],
        sealed_references=data[2],
        validation_records=data[3],
        adapter_audit=data[4],
        owner_reviews={},
        journal_events=events,
        run_end_envelope=end,
    )
    assert final["native_receipt_bindings_verified"] and final["unreviewed"] == 110
    assert not final["strict_threshold_met"] and final["offline_quality_receipt_draft"] is None
