"""Production manager/collector integration with synthetic OS boundary, no model launch."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import home_direct_qualification as native
from potbot.evaluation import home_structured_native_receipts as receipts
from potbot.models import home_native_completion as completion
from potbot.models import home_native_runtime as runtime
from tests.unit.test_home_creator_route import body, make_client
from tests.unit.test_home_direct_qualification import native_observation, pure_observation
from tests.unit.test_home_structured_native_receipts import descriptor, tcp_table


class FakeSession:
    def __init__(self, config, profile):
        self.descriptor = descriptor(profile)
        self.descriptor.update(
            schema=receipts.PROCESS_OPENMP, runtime_environment_witness_sha256="1" * 64
        )
        self.binary = config.private_root / "synthetic.exe"
        self.native_log = config.private_root / "synthetic.log"
        self.runtime_environment = {"native_log_identity_sha256": "2" * 64}
        self.startup_trace = pure_observation(
            profile["base_native_profile"],
            {"owner_identity_sha256": "1" * 64, "intent_id": "2" * 64},
            {"__verbose": {"tokens": [42, native.PURE_EOS_ID], "content": "fixture"}},
        )["startup_tokenizer_trace"]
        self.closed = False

    def guard(self):
        assert not self.closed

    def close(self):
        self.closed = True


class FakeTrace:
    def __init__(self, *a):
        pass

    def mark(self):
        pass

    def sampling_trace(self):
        return "fixture sampler chain: " + " -> ".join(native.NATIVE_EFFECTIVE_CHAIN)

    def close(self):
        pass


@pytest.fixture
def setup(monkeypatch, tmp_path):
    sessions = []
    calls = []
    mode = {"value": "normal"}

    def start(config, profile):
        obj = FakeSession(config, profile)
        sessions.append(obj)
        return obj

    class Transport:
        def __init__(self, profile, d, binary, **kwargs):
            self.profile, self.d = profile, d
            self.approved = kwargs["approved_completion_wire_hashes"]
            self.prompt = ""
            self.content = ""

        def request(self, route, wire, *, before_send=None, final_guard=None, deadline_seconds=300):
            calls.append(route)
            req = json.loads(wire)
            port = 20000 + len(calls)
            witness = receipts.capture_socket_witness(
                self.profile,
                self.d,
                tcp_table(port),
                client=["127.0.0.1", port],
                server=["127.0.0.1", 11457],
                route=route,
                wire_json=wire,
                connection_nonce=content_hash({"n": len(calls)}),
                observed_at=datetime.now(UTC).isoformat(),
                environment_witness_sha256=self.d["runtime_environment_witness_sha256"],
            )
            if route == "/apply-template":
                self.prompt = (
                    "\n".join(m["content"] for m in req["messages"]) + native.PURE_GENERATION_PROMPT
                )
                return canonical_json({"prompt": self.prompt}), witness
            if route == "/tokenize":
                return canonical_json({"tokens": [1, 2, 3]}), witness
            if route == "/v1/chat/completions":
                assert deadline_seconds == 180 and before_send is not None
                assert completion._sha(wire) in self.approved
                before_send(witness)
                assert len(list(tmp_path.glob("operation-*/intent.json"))) == 1
                if mode["value"] == "uncertain":
                    raise TimeoutError("fixture uncertain after intent")
                final_guard()
                data = json.loads(req["messages"][1]["content"].split("\n", 1)[1])
                self.content = canonical_json(
                    {
                        "status": "answered",
                        "answer": data["context"]["controller_verified_projection"]["value"],
                        "missing_field": None,
                    }
                )
                p = self.profile["base_native_profile"]
                settings = json.loads(native_observation(p, req)["raw_settings_json"])
                settings["generation_prompt"] = native.PURE_GENERATION_PROMPT
                ids = [42, native.PURE_EOS_ID]
                if mode["value"] == "bad_token":
                    ids[-1] = 43
                return canonical_json(
                    {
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
                            "tokens": ids,
                            "tokens_predicted": 2,
                        },
                    }
                ), witness
            assert route == "/detokenize" and deadline_seconds == 15
            return canonical_json(
                {
                    "content": self.content
                    + (native.PURE_EOS_PIECE if len(req["tokens"]) == 2 else "")
                }
            ), witness

    monkeypatch.setattr(runtime, "start_owned_native", start)
    monkeypatch.setattr(completion.collect, "ObserverHTTP", Transport)
    monkeypatch.setattr(completion.collect, "TraceWindow", FakeTrace)
    config = SimpleNamespace(private_root=tmp_path)
    m = runtime.ManagedCreatorNativeRuntime(config, None)
    client, actor, log = make_client(m)
    m.actor = actor
    return m, client, actor, log, sessions, calls, mode, tmp_path


def test_actual_managed_route_receipt_and_unload(setup):
    m, client, actor, log, sessions, calls, mode, path = setup
    reply = client.post("/v1/chat/completions", json=body())
    assert reply.status_code == 200, reply.text
    assert reply.json()["usage"]["total_tokens"] == 5
    assert "managed_native_verified_slot" in log.getvalue()
    assert calls == [
        "/apply-template",
        "/tokenize",
        "/v1/chat/completions",
        "/detokenize",
        "/detokenize",
    ]
    assert len(sessions) == 1 and sessions[0].closed and m._session is None
    d = next(path.glob("operation-*"))
    assert {p.name for p in d.iterdir()} == {"admission.json", "intent.json", "terminal.json"}
    intent = json.loads((d / "intent.json").read_bytes())
    terminal = json.loads((d / "terminal.json").read_bytes())
    assert terminal["intent_sha256"] == content_hash(intent)
    assert terminal["input_tokens"] == 3 and terminal["output_tokens"] == 2
    assert "rendered_prompt" not in intent and "raw_response" not in terminal


@pytest.mark.parametrize("mutation", ["uncertain", "bad_token"])
def test_managed_uncertain_never_fallback_or_retry(setup, mutation):
    m, client, actor, log, sessions, calls, mode, path = setup
    mode["value"] = mutation
    reply = client.post("/v1/chat/completions", json=body())
    assert reply.status_code >= 400
    assert calls.count("/v1/chat/completions") == 1 and sessions[0].closed
    d = next(path.glob("operation-*"))
    assert (d / "intent.json").is_file() and not (d / "terminal.json").exists()
    assert "managed_native_verified_slot" not in log.getvalue()


def test_observer_cancel_and_scope_fencing(setup):
    m, client, actor, log, sessions, calls, mode, path = setup
    owner = m.observe(actor)
    assert owner is not None and m.observe(actor) is None
    assert (
        m.admit(
            actor,
            owner,
            operation_id="test",
            profile_sha256="0" * 64,
            source_sha256="1" * 64,
            wire_sha256="2" * 64,
            scope="generic",
            difficulty="standard",
        )
        is None
    )
    m.release_observation(actor, owner)
    assert sessions[0].closed and not calls


def test_same_operation_cannot_replay_even_fresh_manager(setup):
    from potbot.api.openai_compat import parse_chat
    from potbot.controller.home_creator_route import HomeCreatorRoute
    from potbot.domain.errors import StateMismatchError

    m, _, actor, _, sessions, calls, _, path = setup
    route = HomeCreatorRoute(m)
    options = parse_chat(body())
    assert route.run(actor, options, "same-operation").invocations == 1
    fresh = runtime.ManagedCreatorNativeRuntime(m.config, actor)
    with pytest.raises(StateMismatchError):
        HomeCreatorRoute(fresh).run(actor, options, "same-operation")
    assert calls.count("/v1/chat/completions") == 1
    assert len(sessions) == 2 and all(s.closed for s in sessions)
    assert len(list(path.glob("operation-*"))) == 1


def test_windows_native_service_config_selects_next_start_only(monkeypatch, tmp_path):
    import sys
    from dataclasses import replace
    from uuid import uuid4

    from potbot import service
    from potbot.domain.errors import InvalidInputError

    if sys.platform != "win32":
        pytest.skip("Windows service configuration only")
    config = service.ServiceConfig(str(uuid4()), str(uuid4()), str(tmp_path / "policy.json"))
    path = tmp_path / "native-owner.json"
    path.write_text("{}")
    replacement = replace(config, home_creator_native_config=str(path.resolve()))
    replacement.validate()
    for invalid in (
        replace(replacement, host="0.0.0.0", allowed_origins=("http://testserver",)),
        replace(replacement, home_creator_native_config="relative.json"),
    ):
        with pytest.raises(InvalidInputError):
            invalid.validate()
    saved = []
    monkeypatch.setattr(service, "_configuration_snapshot", lambda: (config, "f" * 64))
    monkeypatch.setattr(service, "credential_profile", lambda *args: config.credential_profile)
    monkeypatch.setattr(service, "_atomic_configuration", lambda cfg, **kw: saved.append((cfg, kw)))
    monkeypatch.setattr(service, "manager_action", lambda *a, **k: pytest.fail("must not restart"))
    monkeypatch.setattr(runtime.NativeOwnerConfig, "read", lambda path: object())
    assert service.main(["home-creator-native", "--config", str(path)]) == 0
    assert saved == [(replacement, {"expected_sha256": "f" * 64})]
