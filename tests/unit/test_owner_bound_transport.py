"""Owner transport validates a harmless child process, not a real Ollama endpoint."""

import os
import socket
import struct
import subprocess
import sys
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from potbot.evaluation.routing_resources import ProbeDeferred
from potbot.models import owner_bound_transport as transport
from potbot.models.ollama_generation_profile import LocalGenerationProfile
from potbot.models.ollama_runner import LocalOllamaRunner
from potbot.models.placement_coordinator import (
    PhysicalObservation,
    PlacementCoordinator,
    PlacementSpec,
)

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows owner TCP table")


_CHILD = r"""
import http.server, json, pathlib, sys, time
marker = pathlib.Path(sys.argv[1])
mode = sys.argv[2]
resident = False
row = {"name": "fixture:latest", "digest": "d"*64, "size": 1024, "size_vram": 0}
class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *args): pass
    def answer(self, body):
        with marker.open('a', encoding='ascii') as log:
            log.write(json.dumps(body) + '\n')
        raw = json.dumps(body).encode('ascii')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw) + (20 if mode == 'truncated' else 0)))
        if mode == 'duplicate': self.send_header('Content-Length', str(len(raw)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(raw)
    def do_GET(self):
        if self.path == '/api/version': self.answer({'version': '0.40.17'}); return
        if mode == 'placement': self.answer({'models': [row] if self.path == '/api/tags' or resident else []})
        else: self.answer({'models': [], 'fixture': True})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        global resident
        if mode == 'placement':
            resident = body['keep_alive'] != 0
            self.answer({'model': body['model'], 'done': True, 'done_reason': 'load' if resident else 'unload'})
        else: self.answer(body)
server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
print(server.server_port, flush=True)
server.serve_forever()
"""


def _pin(pid, runner):
    with transport._process(pid) as (birth, image, alive):
        assert alive()
        return transport.OwnerPin(
            runner,
            pid,
            birth,
            image,
            transport._digest(image),
            "b" * 64,
            "c" * 64,
            (
                transport.ModelPin(
                    "fixture:latest",
                    "d" * 64,
                    LocalGenerationProfile(4096, 2, None, False, 7, 128, 60),
                ),
            ),
        )


@pytest.fixture
def child(tmp_path, request):
    marker = tmp_path / "requests.jsonl"
    with subprocess.Popen(
        [sys._base_executable, "-B", "-c", _CHILD, str(marker), getattr(request, "param", "echo")],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        try:
            assert process.stdout is not None
            port = int(process.stdout.readline())
            runner = LocalOllamaRunner(port, "cpu")
            pin = _pin(process.pid, runner)
            yield SimpleNamespace(marker=marker, runner=runner, pin=pin)
        finally:
            process.terminate()
            process.wait(timeout=10)


def _call(child, pin, method, path, data=None, maximum=8192):
    return transport.WindowsOwnerTransport(lambda runner: pin).request(
        child.runner,
        pin.identity,
        method,
        path,
        data=data,
        deadline=time.monotonic() + 10,
        maximum=maximum,
    )


def _load():
    return {
        "model": "fixture:latest",
        "messages": [],
        "stream": False,
        "keep_alive": "60s",
        "options": {"num_ctx": 4096, "num_thread": 2, "num_gpu": 0},
    }


def test_actual_child_established_pid_before_bounded_read_and_empty_post(child):
    assert _call(child, child.pin, "GET", "/api/tags") == {"models": [], "fixture": True}
    assert _call(child, child.pin, "GET", "/api/version") == {"version": "0.40.17"}
    data = _load()
    assert _call(child, child.pin, "POST", "/api/chat", data) == data
    unload = {"model": "fixture:latest", "messages": [], "stream": False, "keep_alive": 0}
    assert _call(child, child.pin, "POST", "/api/chat", unload) == unload
    assert len(child.marker.read_text().splitlines()) == 4


def test_actual_wrong_alive_process_cannot_send_to_child(child):
    # Valid current Python incarnation, but it does not own the server-side tuple.
    wrong = _pin(os.getpid(), child.runner)
    with pytest.raises(ProbeDeferred, match="connected_socket_unverified"):
        _call(child, wrong, "POST", "/api/chat", _load())
    assert not child.marker.exists()


@pytest.mark.parametrize("change", [{"creation_ticks": 1}, {"binary_sha256": "f" * 64}])
def test_wrong_birth_or_binary_never_writes(child, change):
    with pytest.raises(ProbeDeferred, match="process_pin_mismatch"):
        _call(child, replace(child.pin, **change), "POST", "/api/chat", _load())
    assert not child.marker.exists()


@pytest.mark.parametrize(
    ("method", "path", "data"),
    [
        ("GET", "/api/show", None),
        ("POST", "/api/chat", {**_load(), "messages": [{"role": "user", "content": "fixture"}]}),
        ("POST", "/api/chat", {**_load(), "model": "unknown:latest"}),
        (
            "POST",
            "/api/chat",
            {**_load(), "options": {"num_ctx": 4096, "num_thread": 2, "num_gpu": False}},
        ),
        ("POST", "/api/chat", {**_load(), "keep_alive": -1}),
        ("POST", "/api/chat", {**_load(), "keep_alive": 0}),
    ],
)
def test_nonplacement_operations_refused_before_connection(child, method, path, data):
    with pytest.raises(ProbeDeferred, match="owner_transport_.*denied"):
        _call(child, child.pin, method, path, data)
    assert not child.marker.exists()


def test_response_maximum_and_pin_revocation(child):
    with pytest.raises(ProbeDeferred, match="response_invalid"):
        _call(child, child.pin, "GET", "/api/tags", maximum=1)
    assert len(child.marker.read_text().splitlines()) == 1
    with pytest.raises(ProbeDeferred, match="pin_unverified"):
        transport.WindowsOwnerTransport(lambda runner: None).request(
            child.runner,
            child.pin.identity,
            "GET",
            "/api/tags",
            data=None,
            deadline=time.monotonic() + 10,
            maximum=8192,
        )
    assert len(child.marker.read_text().splitlines()) == 1


def test_tuple_exact_direction_and_established_state():
    address = struct.unpack("<I", socket.inet_aton("127.0.0.1"))[0]

    def row(state, local, remote, pid):
        return bytes(
            transport._TcpRow(
                state, address, socket.htons(local), address, socket.htons(remote), pid
            )
        )

    raw = (
        struct.pack("<I", 3)
        + row(2, 11455, 52000, 2)
        + row(5, 52000, 11455, 5)
        + row(5, 11455, 52000, 7)
    )
    assert transport._server_pid(raw, ("127.0.0.1", 52000), ("127.0.0.1", 11455)) == 7
    with pytest.raises(ProbeDeferred, match="table_invalid"):
        transport._server_pid(struct.pack("<I", 999), ("127.0.0.1", 52000), ("127.0.0.1", 11455))
    raw += row(5, 11455, 52000, 8)
    raw = struct.pack("<I", 4) + raw[4:]
    with pytest.raises(ProbeDeferred, match="tuple_unverified"):
        transport._server_pid(raw, ("127.0.0.1", 52000), ("127.0.0.1", 11455))


@pytest.mark.parametrize("child", ["duplicate", "truncated"], indirect=True)
def test_bad_http_framing_is_not_a_verified_response(child):
    with pytest.raises(ProbeDeferred, match="owner_transport_response_.*"):
        _call(child, child.pin, "GET", "/api/tags")


@pytest.mark.parametrize("child", ["placement"], indirect=True)
def test_coordinator_real_same_socket_transport_with_fixture(child, tmp_path):
    pin = child.pin
    model = pin.models[0]
    spec = PlacementSpec(
        child.runner, model.model, model.manifest, model.generation, "reasoning", "simple", 4096, 0
    )
    authority = Mock()
    authority.permitted.return_value = True
    authority.owner.return_value = pin.identity
    authority.physical.side_effect = lambda *a, **kw: PhysicalObservation(
        time.monotonic(), 16000, 6000, True, True
    )
    authority.runner_idle.return_value = True
    coordinator = PlacementCoordinator(
        (tmp_path / "lease.sqlite").resolve(),
        authority,
        transport.WindowsOwnerTransport(lambda runner: pin),
    )
    lease = coordinator.acquire(spec)
    coordinator.validate_dispatch(spec, lease)
    coordinator.finish(spec, lease, terminal=True)
    assert child.marker.exists()
    # No actual inference, only fixture tags/ps/load. Expiry age is simulated.
    import sqlite3

    with sqlite3.connect(coordinator.ledger) as db:
        db.execute("UPDATE placement SET idle_since=0")
    assert coordinator.unload_idle(spec)
