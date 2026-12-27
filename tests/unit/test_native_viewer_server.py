"""Actual private loopback relay; Home/Syn/application records remain synthetic."""

import base64
import json
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect

from potbot.desktop_remote_viewer_server import ViewerAssets, ViewerServer


@pytest.fixture
def relay():
    events = []
    gone = threading.Event()
    server = ViewerServer(
        scope="Native viewer fixture",
        changed=lambda value: events.append(("input", value)),
        lost=gone.set,
    )
    stream, epoch = str(uuid4()), str(uuid4())

    class API:
        def __init__(self):
            self.sent = bytearray()
            self.output = deque()
            self.calls = []
            self.sequence = 0
            self.input = False
            self.epoch = epoch

        def viewer(self, operation, value):
            self.calls.append(operation)
            if operation == "detach":
                return {"streamId": stream, "state": "detached", "applicationsStopped": False}
            if operation == "input":
                self.input = value["enabled"]
            if operation == "exchange":
                incoming = base64.b64decode(value["data"], validate=True)
                assert len(incoming) <= 2048
                self.sent.extend(incoming)
                self.sequence += 1
            result = {
                "streamId": stream,
                "guiEpoch": self.epoch,
                "sequence": self.sequence,
                "viewOnly": not self.input,
                "expiresAt": (datetime.now(UTC) + timedelta(seconds=25)).isoformat(),
            }
            if operation == "exchange":
                result.update(
                    data=base64.b64encode(self.output.popleft() if self.output else b"").decode(),
                    more=False,
                )
            return result

    api = API()
    server.api = api
    server.remote = {"streamId": stream, "guiEpoch": epoch, "token": "synthetic-home-ticket"}
    yield server, api, events, gone
    server.close()
    server.thread.join(3)
    if server.detach_thread is not None:
        server.detach_thread.join(3)
    assert not server.thread.is_alive()


def fetch(url):
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=3)


def wait_for(predicate):
    end = time.monotonic() + 3
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("Private loopback relay did not settle")


def test_only_pinned_offline_assets_and_exact_private_config_are_served(relay):
    server, api, _events, _gone = relay
    assert len(ViewerAssets().assets) >= 70
    with fetch(server.origin + "/native/hub.html") as response:
        assert response.status == 200 and response.headers["Cache-Control"] == "no-store"
        assert b"/native/qwebchannel.js" in response.read()
    with fetch(server.origin + "/native/config/" + server.secret) as response:
        value = json.loads(response.read())
        assert value["channel"] == server.channel and value["scope"] == "Native viewer fixture"
        assert "synthetic-home-ticket" not in json.dumps(value)
        assert "token" not in value and "Authorization" not in value
    for path in (
        "/native/config/wrong",
        "/../../private",
        "/xpra-html5/../secret",
        "/native/hub.html?secret=other",
    ):
        with pytest.raises(urllib.error.HTTPError) as failure:
            fetch(server.origin + path)
        assert failure.value.code == 404
        failure.value.close()
    assert api.calls == []


def test_wrong_origin_and_ticket_cannot_claim_the_single_native_stream(relay):
    server, api, _events, _gone = relay
    url = server.origin.replace("http:", "ws:") + "/v1/xpra/ws?ticket=" + server.ticket
    for selected, origin in ((url, "http://other.invalid"), (url + "x", server.origin)):
        with pytest.raises(InvalidStatus):
            connect(selected, origin=origin, subprotocols=["binary"], proxy=None, open_timeout=2)
    assert not server.claimed and api.calls == []
    with connect(url, origin=server.origin, subprotocols=["binary"], proxy=None, open_timeout=2):
        assert server.claimed
        with pytest.raises(InvalidStatus):
            connect(url, origin=server.origin, subprotocols=["binary"], proxy=None, open_timeout=2)


def test_actual_websocket_preserves_byte_order_bounds_and_detach_never_stops_apps(relay):
    server, api, _events, gone = relay
    expected = bytes(range(256)) * 47
    api.output.extend(expected[index : index + 4096] for index in range(0, len(expected), 4096))
    url = server.origin.replace("http:", "ws:") + "/v1/xpra/ws?ticket=" + server.ticket
    client_data = bytes(range(255, -1, -1)) * 29
    with connect(
        url, origin=server.origin, subprotocols=["binary"], proxy=None, open_timeout=2
    ) as channel:
        channel.send(client_data)
        received = bytearray()
        while len(received) < len(expected):
            received.extend(channel.recv(timeout=3))
        assert received == expected
        wait_for(lambda: bytes(api.sent) == client_data)
        server.controls.put(True)
        wait_for(lambda: server.input_enabled)
        server.controls.put(False)
        wait_for(lambda: not server.input_enabled)
    assert gone.wait(3) and server.retired.is_set()
    server.close()
    if server.detach_thread is not None:
        server.detach_thread.join(3)
    assert api.calls.count("detach") == 1 and set(api.calls) <= {"exchange", "input", "detach"}


def test_epoch_change_fences_the_original_viewer_without_replaying_any_input(relay):
    server, api, _events, gone = relay
    api.epoch = str(uuid4())
    url = server.origin.replace("http:", "ws:") + "/v1/xpra/ws?ticket=" + server.ticket
    with connect(
        url, origin=server.origin, subprotocols=["binary"], proxy=None, open_timeout=2
    ) as channel:
        with pytest.raises(ConnectionClosed):
            channel.recv(timeout=3)
    assert gone.wait(3) and api.calls == ["exchange", "detach"]
    assert not server.input_enabled and server.stopped.is_set()


@pytest.mark.parametrize(
    "empty_flood", [False, True], ids=["paired-key-packets", "bounded-empty-flood"]
)
def test_ready_key_press_and_release_share_one_bounded_rpc(relay, monkeypatch, empty_flood):
    from types import SimpleNamespace

    import potbot.desktop_remote_viewer_server as implementation

    server, api, _events, gone = relay
    packets = deque([b""] * 40 if empty_flood else [b"press", b"release"])
    reads, exchanges = [], []

    class Channel:
        def recv(self, *, timeout):
            reads.append(timeout)
            if not packets:
                raise TimeoutError
            return packets.popleft()

        def close(self):
            pass

    original = api.viewer

    def call(operation, value):
        if operation == "exchange":
            exchanges.append(base64.b64decode(value["data"], validate=True))
            server.stopped.set()
        return original(operation, value)

    api.viewer = call
    # Deterministic queued packets; the separate actual socket tests retain
    # real byte ordering, chunk bounds, origin and one-use ticket coverage.
    monkeypatch.setattr(implementation, "time", SimpleNamespace(monotonic=lambda: 1.0))
    server.handle(Channel())
    assert exchanges == ([b""] if empty_flood else [b"pressrelease"])
    assert len(reads) == (32 if empty_flood else 3)
    assert api.calls.count("detach") == 1 and gone.is_set()


def test_shutdown_is_once_off_ui_thread_and_does_not_block_on_handler(monkeypatch):
    server = ViewerServer(scope="Synthetic shutdown", changed=lambda _: None, lost=lambda: None)
    entered = threading.Event()
    release = threading.Event()
    shutdown_threads = []
    original = server.server.shutdown

    def delayed_shutdown():
        shutdown_threads.append(threading.current_thread())
        entered.set()
        assert release.wait(3)
        original()

    monkeypatch.setattr(server.server, "shutdown", delayed_shutdown)
    try:
        server.close()
        assert entered.wait(1)
        assert server.stopped.is_set()
        assert shutdown_threads == [server.shutdown_thread]
        assert server.shutdown_thread is not threading.current_thread()
        server.close()
        assert len(shutdown_threads) == 1
    finally:
        release.set()
        server.shutdown_thread.join(5)
        server.thread.join(5)
    assert not server.shutdown_thread.is_alive()
    assert not server.thread.is_alive()
