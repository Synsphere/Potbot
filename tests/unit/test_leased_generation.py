"""Real same-socket synthetic staged generation, no actual model or GPU use."""

import sqlite3
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from potbot.evaluation.routing_resources import ProbeDeferred
from potbot.models.leased_generation import ManagedGenerationParticipant
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import LocalOllamaRunner
from potbot.models.owner_bound_transport import ModelPin, WindowsOwnerTransport, _digest, _process
from potbot.models.owner_pin_registry import OwnerPublisher, OwnerResolver, create_publication_epoch
from potbot.models.placement_coordinator import (
    PhysicalObservation,
    PlacementCoordinator,
    PlacementSpec,
)
from potbot.models.providers.contracts import (
    ProviderAPIError,
    ProviderRequest,
    ProviderSelection,
    ProviderTextDelta,
)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows verified loopback socket")

_CHILD = r"""
import http.server, json, pathlib, sys
marker=pathlib.Path(sys.argv[1]); name=sys.argv[2]; digest=sys.argv[3]; mode=sys.argv[4]
resident=False
row={'name':name,'digest':digest,'size':1024,'size_vram':1024}
class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*args): pass
    def answer(self, value, status=200):
        raw=json.dumps(value).encode('ascii')
        self.send_response(status); self.send_header('Content-Length',str(len(raw)))
        self.send_header('Connection','close'); self.end_headers(); self.wfile.write(raw)
    def do_GET(self):
        if self.path=='/api/tags': self.answer({'models':[row]})
        elif self.path=='/api/ps': self.answer({'models':[row] if resident else []})
        else: self.answer({'version':'0.40.17'})
    def do_POST(self):
        global resident
        body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        assert body['model']==name
        if not body['messages']:
            resident=body['keep_alive']!=0; kind='load' if resident else 'unload'
            result={'model':name,'done':True,'done_reason':kind}
        else:
            assert resident
            kind='infer'
            result={'model':name,'done':True,'done_reason':'stop','message':{'role':'assistant','content':'fixture reply'},'prompt_eval_count':5,'eval_count':3}
        with marker.open('a',encoding='ascii') as log: log.write(kind+'\n')
        self.answer(result,503 if mode=='bad' and kind=='infer' else 200)
server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
print(server.server_port,flush=True); server.serve_forever()
"""


@contextmanager
def _child(tmp_path, name, digest, mode="ok"):
    marker = tmp_path / (name.replace(":", "-") + ".txt")
    with subprocess.Popen(
        [sys._base_executable, "-B", "-c", _CHILD, str(marker), name, digest, mode],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        try:
            assert process.stdout is not None
            runner = LocalOllamaRunner(int(process.stdout.readline()), "gpu")
            yield SimpleNamespace(
                runner=runner, marker=marker, pid=process.pid, name=name, digest=digest
            )
        finally:
            process.terminate()
            process.wait(timeout=10)


@pytest.fixture
def workflow(tmp_path, request):
    with ExitStack() as stack:
        a = stack.enter_context(
            _child(tmp_path, "proposal:fixture", "a" * 64, getattr(request, "param", "ok"))
        )
        b = stack.enter_context(_child(tmp_path, "synthesis:fixture", "b" * 64))
        owner_dir = tmp_path / "owners"
        owner_dir.mkdir()
        epoch = create_publication_epoch(owner_dir.resolve(), (a.runner.port, b.runner.port))
        profile = LocalGenerationProfile(4096, 4, 99, False, 7, 128, 60, minimum_vram_fraction=0.9)
        specs = (
            PlacementSpec(a.runner, a.name, a.digest, profile, "reasoning", "simple", 12288, 4800),
            PlacementSpec(b.runner, b.name, b.digest, profile, "synthesis", "complex", 12288, 4800),
        )
        for child in (a, b):
            with _process(child.pid) as (_, image, _):
                publisher = OwnerPublisher(
                    epoch.directory,
                    epoch.epoch,
                    child.runner.port,
                    epoch.private[child.runner.port],
                )
                publisher.publish(
                    child.runner,
                    child.pid,
                    image,
                    _digest(image),
                    "c" * 64,
                    (ModelPin(child.name, child.digest, profile),),
                )
        resolver = OwnerResolver.from_environment(epoch.readers())
        assert resolver is not None
        transport = WindowsOwnerTransport(resolver)
        authority = Mock()
        authority.owner.side_effect = lambda runner: (
            resolver(runner).identity if resolver(runner) else None
        )
        authority.permitted.side_effect = lambda spec: spec in specs
        authority.runner_idle.return_value = True  # Fixture exclusive custody, no real endpoint.
        authority.physical.side_effect = lambda spec, **kw: PhysicalObservation(
            time.monotonic(), 16000, 6000, True, True
        )
        coordinator = PlacementCoordinator(
            (tmp_path / "ledger.sqlite").resolve(), authority, transport
        )
        participant = ManagedGenerationParticipant(
            coordinator, transport, lambda _request: None, lambda _spec: specs
        )
        yield SimpleNamespace(
            a=a,
            b=b,
            specs=specs,
            coordinator=coordinator,
            participant=participant,
            authority=authority,
        )


def _request(spec):
    return ProviderRequest(
        ProviderSelection("ollama", spec.model),
        "synthetic stage",
        max_output_tokens=128,
        timeout_seconds=10,
        max_response_bytes=8192,
        ollama_manifest_sha256=spec.manifest,
    )


def _events(f, spec, **kwargs):
    return list(f.participant.events(spec, _request(spec), lambda: False, **kwargs))


def _receipts(f):
    with sqlite3.connect(f.coordinator.ledger) as db:
        return db.execute(
            "SELECT role,level,state,binding FROM placement_dispatch ORDER BY observed_at"
        ).fetchall()


def test_staged_workflow_warm_reuse_then_verified_gpu_switch(workflow):
    f = workflow
    a, b = f.specs
    loads, dispatches = Mock(), Mock()
    assert any(
        isinstance(event, ProviderTextDelta)
        for event in _events(f, a, before_load=loads, before_dispatch=dispatches)
    )
    _events(f, a, before_load=loads, before_dispatch=dispatches)
    _events(f, b, before_load=loads, before_dispatch=dispatches)
    assert f.a.marker.read_text().splitlines() == ["load", "infer", "infer", "unload"]
    assert f.b.marker.read_text().splitlines() == ["load", "infer"]
    assert loads.call_count == 2 and dispatches.call_count == 3
    receipts = _receipts(f)
    assert [r[:3] for r in receipts] == [
        ("reasoning", "simple", "terminal"),
        ("reasoning", "simple", "terminal"),
        ("synthesis", "complex", "terminal"),
    ]
    assert len({r[3] for r in receipts}) == 3 and all(len(r[3]) == 64 for r in receipts)


def test_one_use_request_bound_lease_cannot_dispatch_twice(workflow):
    f = workflow
    spec = f.specs[0]
    lease = f.coordinator.acquire(spec)
    binding = f.participant._binding(lease, _request(spec))
    f.coordinator.begin_dispatch(spec, lease, binding)
    with pytest.raises(ProbeDeferred, match="lease_mismatch"):
        f.coordinator.begin_dispatch(spec, lease, binding)
    with pytest.raises(ProbeDeferred, match="dispatch_receipt_mismatch"):
        f.coordinator.settle_dispatch(spec, lease, "f" * 64, "terminal")
    f.coordinator.settle_dispatch(spec, lease, binding, "unsent")
    assert f.a.marker.read_text().splitlines() == ["load"]
    assert _receipts(f)[0][2] == "unsent"


def test_pre_send_gate_failure_records_unsent_and_no_inference(workflow):
    f = workflow
    spec = f.specs[0]

    def refused():
        raise ProviderAPIError("cancelled", dispatched=False)

    with pytest.raises(ProviderAPIError) as error:
        _events(f, spec, before_dispatch=refused)
    assert not error.value.dispatched
    assert f.a.marker.read_text().splitlines() == ["load"]
    assert _receipts(f)[0][2] == "unsent"
    _events(f, spec)
    assert f.a.marker.read_text().splitlines() == ["load", "infer"]


@pytest.mark.parametrize("workflow", ["bad"], indirect=True)
def test_possible_send_failure_is_durable_uncertainty_and_never_evicted(workflow):
    f = workflow
    a, b = f.specs
    with pytest.raises(ProviderAPIError) as error:
        _events(f, a)
    assert error.value.dispatched and _receipts(f)[0][2] == "uncertain"
    assert not f.coordinator.unload_idle(a, switch_to=b)
    with pytest.raises(ProviderAPIError):
        _events(f, b)
    assert f.a.marker.read_text().splitlines() == ["load", "infer"] and not f.b.marker.exists()


def test_wrong_model_and_missing_exact_role_never_load(workflow):
    f = workflow
    spec = f.specs[0]
    changed = replace(spec, role="coding")
    with pytest.raises(ProviderAPIError) as error:
        _events(f, changed)
    assert not error.value.dispatched
    assert not f.a.marker.exists()


def test_home_route_uses_explicit_node_requirement_and_demand_load(workflow):
    from uuid import uuid4

    from potbot.api.openai_compat import CompatibilityError, OpenAICompatibility
    from potbot.domain.auth import WorkspaceContext
    from potbot.models.hosted_policy import HostedPolicy, RateRule

    f = workflow
    policy = HostedPolicy(
        rules=tuple(
            RateRule(
                "ollama",
                s.model,
                0,
                0,
                (s.role,),
                None,
                s.manifest,
                s.runner,
                ollama_generation=s.profile,
            )
            for s in f.specs
        )
    )
    compatibility = OpenAICompatibility(
        lambda _context: {"models": []},
        policy,
        Mock(),
        log=Mock(),
        select=lambda *_args: [],
        specialized_routing=True,
        managed_participant=f.participant,
        placement_spec_for=lambda model, role, level: next(
            (s for s in f.specs if (s.model, s.role, s.level) == (model, role, level)), None
        ),
        managed_candidates=lambda context, role, level: [
            s for s in f.specs if (s.role, s.level) == (role, level)
        ],
    )
    actor = WorkspaceContext(uuid4(), uuid4())
    options = {"max_output_tokens": 128, "temperature": 0.0, "top_p": None}
    [proposal] = compatibility._specialist_routes(actor, "reasoning", "quick task", [])
    assert proposal["_placement_requirement"]["difficulty"] == "simple"
    assert not f.a.marker.exists()  # Listing demand candidates has not loaded anything.
    result = compatibility._invoke(
        proposal, "", "synthetic proposal", options, lambda _text: None, "fixture"
    )
    assert result[0] == "fixture reply"
    [synthesis] = compatibility._specialist_routes(actor, "synthesis", "word " * 101, [])
    assert (
        synthesis["_placement_requirement"]["role"] == "synthesis"
        and synthesis["_placement_requirement"]["difficulty"] == "complex"
    )
    assert not f.b.marker.exists()
    result = compatibility._invoke(
        synthesis, "", "synthetic synthesis", options, lambda _text: None, "fixture"
    )
    assert result[0] == "fixture reply"
    assert f.a.marker.read_text().splitlines() == ["load", "infer", "unload"]
    assert f.b.marker.read_text().splitlines() == ["load", "infer"]
    missing = {key: value for key, value in synthesis.items() if key != "_placement_requirement"}
    with pytest.raises(CompatibilityError, match="exact node requirement"):
        compatibility._invoke(
            missing, "", "synthetic missing", options, lambda _text: None, "fixture"
        )
    assert f.b.marker.read_text().splitlines() == ["load", "infer"]


def test_opt_in_provider_denies_missing_spec_without_raw_fallback(workflow):
    from potbot.models.providers import HostedProviderClient

    f = workflow
    spec = f.specs[0]
    raw = Mock(side_effect=AssertionError("raw client must never be used"))
    client = HostedProviderClient(
        lambda _ref: "",
        local_runner=lambda _model: spec.runner,
        local_generation=lambda _model: spec.profile,
        managed_participant=f.participant,
        placement_spec_for=lambda _request: None,
    )
    try:
        client._client = raw
        with pytest.raises(ProviderAPIError, match="managed_placement_requirement_missing"):
            client._check_local_model(_request(spec))
        with pytest.raises(ProviderAPIError, match="managed_placement_requirement_missing"):
            client._local_events(_request(spec), lambda: False)
        assert not raw.called and not f.a.marker.exists()
    finally:
        client.close()
