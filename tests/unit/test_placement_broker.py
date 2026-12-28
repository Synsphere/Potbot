"""Broker custody tests use manager-private stdio child processes, no sockets/models."""

import hmac
import json
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from potbot.domain.serialization import content_hash
from potbot.evaluation.routing_resources import ProbeDeferred
from potbot.models.leased_generation import ManagedGenerationParticipant
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import LocalOllamaRunner
from potbot.models.owner_bound_transport import ModelPin, _digest
from potbot.models.placement_broker import ManagerOwnedBroker, ReadOnlyNativeBackend
from potbot.models.placement_coordinator import (
    PhysicalObservation,
    PlacementCoordinator,
    PlacementSpec,
)
from potbot.models.private_stdio_backend import PrivateStdioBackend, ReviewedStdioRuntime
from potbot.models.providers.contracts import ProviderRequest, ProviderSelection, ProviderTextDelta
from potbot.models.providers.ollama_cpu import ollama_cpu_chat_body

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="Windows verified private child process"
)

_CHILD = r"""
import base64,json,pathlib,sys
name,digest,marker=sys.argv[1:4]; resident=False
row={'name':name,'digest':digest,'size':1024,'size_vram':1024}
for line in sys.stdin.buffer:
    frame=json.loads(line); path=frame['path']; raw=base64.b64decode(frame['payload'])
    if frame['method']=='GET':
        if path=='/api/tags': result={'models':[row]}
        elif path=='/api/ps': result={'models':[row] if resident else []}
        else: result={'version':'fixture-private-stdio'}
    else:
        body=json.loads(raw); assert body['model']==name
        if not body['messages']:
            resident=body['keep_alive']!=0; kind='load' if resident else 'unload'
            result={'model':name,'done':True,'done_reason':kind}
        else:
            assert resident; kind='infer'
            result={'model':name,'done':True,'done_reason':'stop','message':{'role':'assistant','content':'fixture stdio reply'},'prompt_eval_count':5,'eval_count':3}
        with pathlib.Path(marker).open('a',encoding='ascii') as log: log.write(kind+'\n')
    sys.stdout.write(json.dumps({'id':frame['id'],'result':result})+'\n');sys.stdout.flush()
"""


class FixtureMux:
    kind = "fixture-private-stdio-v1"

    def __init__(self, backends):
        self.backends = backends

    def current_pin(self, runner):
        backend = self.backends.get(runner)
        return backend.current_pin(runner) if backend else None

    def exclusive(self, pin):
        return self.backends[pin.runner].exclusive(pin)

    def exchange(self, pin, method, path, payload, **kwargs):
        return self.backends[pin.runner].exchange(pin, method, path, payload, **kwargs)


@pytest.fixture
def private(tmp_path):
    profile = LocalGenerationProfile(4096, 4, 99, False, 7, 128, 60, minimum_vram_fraction=0.9)
    binary = Path(sys._base_executable).resolve(strict=True)
    digest = _digest(binary)
    specs, backends, markers = [], {}, []
    try:
        for port, role, level, name, manifest in (
            (11455, "reasoning", "simple", "fixture-a:latest", "a" * 64),
            (11453, "synthesis", "complex", "fixture-b:latest", "b" * 64),
        ):
            runner = LocalOllamaRunner(port, "gpu")  # Logical ledger ID; no socket bound.
            marker = tmp_path / (name.replace(":", "-") + ".txt")
            args = ("-B", "-c", _CHILD, name, manifest, str(marker))
            registration = ReviewedStdioRuntime(
                "reviewed-test-fixture",
                binary,
                digest,
                args,
                content_hash(["reviewed-test-fixture", digest, args]),
            )
            backend = PrivateStdioBackend(
                registration, runner, (ModelPin(name, manifest, profile),)
            )
            backends[runner] = backend
            markers.append(marker)
            specs.append(PlacementSpec(runner, name, manifest, profile, role, level, 12288, 4800))
        broker = ManagerOwnedBroker((tmp_path / "ledger.sqlite").resolve(), FixtureMux(backends))
        authority = Mock()
        authority.permitted.side_effect = lambda spec: spec in specs
        authority.owner.side_effect = lambda runner: (
            broker.current_pin(runner).identity if broker.current_pin(runner) else None
        )
        authority.runner_idle.side_effect = broker.runner_idle
        authority.physical.side_effect = lambda spec, **kwargs: PhysicalObservation(
            time.monotonic(), 16000, 6000, True, True
        )
        manager = PlacementCoordinator(broker.ledger, authority, broker, require_broker=True)
        participant = ManagedGenerationParticipant(
            manager, broker, lambda _request: None, lambda _spec: specs
        )
        yield SimpleNamespace(
            specs=specs,
            backends=backends,
            markers=markers,
            broker=broker,
            manager=manager,
            participant=participant,
        )
    finally:
        for backend in backends.values():
            backend.close()


def _request(spec):
    return ProviderRequest(
        ProviderSelection("ollama", spec.model),
        "fixture only",
        max_output_tokens=128,
        timeout_seconds=10,
        max_response_bytes=8192,
        ollama_manifest_sha256=spec.manifest,
    )


def test_private_manager_broker_two_stage_generation_and_switch(private):
    f = private
    a, b = f.specs
    assert f.broker.status(a.runner)["idle_verified"] and not f.broker.ledger.exists()

    def run(spec):
        return list(f.participant.events(spec, _request(spec), lambda: False))

    assert any(isinstance(event, ProviderTextDelta) for event in run(a))
    run(a)
    run(b)
    assert f.markers[0].read_text().splitlines() == ["load", "infer", "infer", "unload"]
    assert f.markers[1].read_text().splitlines() == ["load", "infer"]
    assert f.broker.status(a.runner)["idle_verified"] and f.broker.status(b.runner)["idle_verified"]
    with sqlite3.connect(f.broker.ledger) as db:
        kinds = db.execute(
            "SELECT kind,state FROM placement_broker_request ORDER BY observed_at"
        ).fetchall()
    assert kinds == [
        ("load", "returned"),
        ("generation", "returned"),
        ("generation", "returned"),
        ("unload", "returned"),
        ("load", "returned"),
        ("generation", "returned"),
    ]


def test_private_broker_rejects_raw_post_and_changed_generation_payload(private):
    f = private
    spec = f.specs[0]
    lease = f.manager.acquire(spec)
    with pytest.raises(ProbeDeferred, match="control_token_required"):
        f.broker.request(
            spec.runner,
            lease.owner,
            "POST",
            "/api/chat",
            data={},
            deadline=time.monotonic() + 5,
            maximum=8192,
        )
    request = _request(spec)
    binding = f.participant._binding(lease, request)
    body = ollama_cpu_chat_body(request, spec.runner, spec.profile)
    payload = json.dumps(body, separators=(",", ":")).encode("ascii")
    wire = hmac.digest(bytes.fromhex(lease.token), payload, "sha256").hex()
    f.manager.begin_dispatch(spec, lease, binding, wire_binding=wire)
    with pytest.raises(ProbeDeferred, match="dispatch_binding_mismatch"):
        f.broker.generation_exchange(
            spec,
            lease,
            binding,
            json.dumps(
                {**body, "messages": [{"role": "user", "content": "different fixture"}]},
                separators=(",", ":"),
            ).encode("ascii"),
            deadline=time.monotonic() + 5,
            maximum=8192,
            before_send=lambda: None,
            on_attempt=lambda: None,
            cancelled=lambda: False,
        )
    f.manager.settle_dispatch(spec, lease, binding, "unsent")
    assert f.markers[0].read_text().splitlines() == ["load"]


def test_bare_native_owner_registration_is_metadata_only(private, tmp_path):
    f = private
    spec = f.specs[0]
    pin = f.broker.current_pin(spec.runner)
    raw = Mock(current_pin=Mock(return_value=pin))
    broker = ManagerOwnedBroker((tmp_path / "another.sqlite").resolve(), ReadOnlyNativeBackend(raw))
    assert not broker.status(spec.runner)["exclusive_custody"] and not broker.ledger.exists()
    with pytest.raises(ProbeDeferred, match="isolation_unproven"):
        broker.control_request(spec, pin.identity, "a" * 64, {}, deadline=time.monotonic() + 5)
    raw.request.assert_not_called()
    assert not broker.ledger.exists()


def test_control_intent_binds_load_not_unload(private):
    from hashlib import sha256

    f = private
    spec = f.specs[0]
    pin = f.broker.current_pin(spec.runner)
    token = "a" * 64
    planned = {
        "model": spec.model,
        "messages": [],
        "stream": False,
        "keep_alive": "60s",
        "options": {"num_ctx": 4096, "num_thread": 4, "num_gpu": 99},
    }
    payload = json.dumps(planned, separators=(",", ":")).encode("ascii")
    with f.manager._locked() as db:
        f.manager._write(db, spec, pin.identity, "uncertain", token)
        db.execute(
            "INSERT INTO placement_control_intent VALUES (?,?,?,?,?,?,?,?)",
            (
                sha256(token.encode("ascii")).hexdigest(),
                "load",
                spec.identity,
                spec.scope,
                pin.identity,
                spec.runner.port,
                hmac.digest(bytes.fromhex(token), payload, "sha256").hex(),
                time.monotonic(),
            ),
        )
    with pytest.raises(ProbeDeferred, match="control_intent_mismatch"):
        f.broker.control_request(
            spec,
            pin.identity,
            token,
            {"model": spec.model, "messages": [], "stream": False, "keep_alive": 0},
            deadline=time.monotonic() + 5,
        )
    assert not f.markers[0].exists()
