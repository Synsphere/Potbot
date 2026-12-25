"""Contract tests without downloading a browser or starting unconfined Chromium."""

import subprocess
import sys
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.tools.x11_workspace_server import WorkspaceXServer, create_app
from potbot.tools.xpra_browser_control import BrowserControlChannel
from potbot.tools.xpra_browser_worker import validate_command


@pytest.mark.parametrize(
    "bad",
    [
        {"op": "cdp", "method": "Runtime.evaluate", "params": {"expression": "document.cookie"}},
        {"op": "cdp", "method": "Target.attachToTarget"},
        {"op": "navigate", "url": "file:///etc/shadow"},
        {"op": "navigate", "url": "javascript:alert(1)"},
        {"op": "navigate", "url": "https://user:secret@example.org"},
        {"op": "input.pointer", "action": "click", "x": -10, "y": 50},
        {"op": "input.keyboard", "action": "type", "text": "x" * 1025},
        {"op": "role.click", "role": "generic", "name": "click anywhere"},
        {"op": "role.click", "role": "button", "name": "", "selector": "*"},
        {"op": "sample", "image": "yes"},
        {"op": "inspect.at", "x": 10, "y": True},
        {"op": "inspect.start", "argv": ["/bin/sh"]},
    ],
)
def test_unsafe_commands_denied(bad):
    with pytest.raises(ValueError):
        validate_command(bad)


@pytest.mark.parametrize(
    "good",
    [
        {"op": "inspect.start"},
        {"op": "inspect.poll"},
        {"op": "accessibility"},
        {"op": "role.click", "role": "button", "name": "Save"},
        {"op": "role.fill", "role": "textbox", "name": "Email", "text": "example@example.org"},
        {"op": "navigate", "url": "file:///home/fixtures/index.html"},
        {"op": "input.pointer", "action": "wheel", "x": 20, "y": 100, "deltaY": -120},
        {"op": "input.keyboard", "action": "press", "key": "Tab"},
        {"op": "cdp", "method": "CSS.getMatchedStylesForNode", "params": {"nodeId": 23}},
        {
            "op": "cdp",
            "method": "Input.dispatchMouseEvent",
            "params": {"type": "mouseMoved", "x": 20, "y": 30},
        },
    ],
)
def test_safe_operations_admitted(good):
    assert validate_command(good) is good


def test_stdio_rpc_is_bounded_and_serialized():
    # An innocuous fixture process stands in for the admitted browser worker.
    script = """import sys,json
for line in sys.stdin:
 request=json.loads(line)
 print(json.dumps({'id':request['id'],'ok':True,'result':{'op':request['command']['op']}}),flush=True)
"""
    proc = subprocess.Popen(
        [sys.executable, "-u", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    try:
        channel = BrowserControlChannel(proc, startup_required=False)
        assert channel.call({"op": "state"}) == {"op": "state"}
        assert channel.call({"op": "inspect.poll"}) == {"op": "inspect.poll"}
        with pytest.raises(InvalidInputError):
            channel.call({"op": "cdp", "method": "Runtime.evaluate"})
        channel.close()
    finally:
        proc.terminate()
        proc.wait(timeout=4)


def test_disconnect_fences_session_and_never_replays():
    script = "import sys; sys.stdin.readline(); sys.exit(0)"
    proc = subprocess.Popen(
        [sys.executable, "-u", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    try:
        channel = BrowserControlChannel(proc, startup_required=False)
        with pytest.raises(StateMismatchError):
            channel.call({"op": "role.click", "role": "button", "name": "Submit"}, timeout=2)
        with pytest.raises(StateMismatchError):
            channel.call({"op": "state"}, timeout=1)
    finally:
        proc.wait(timeout=4)


@pytest.mark.parametrize(
    ("ok", "marker"), [(False, True), (False, 1), (False, "true"), (False, None), (True, True)]
)
def test_worker_fence_or_invalid_marker_retires_live_channel_without_another_write(ok, marker):
    # Keep the worker alive after its first reply. The host must retire the
    # channel immediately, not wait for process exit or dispatch another call.
    reply = {"id": 1, "ok": ok, "session_fenced": marker, "result": {}}
    script = f"""import sys,json
count=0
for line in sys.stdin:
 count+=1
 request=json.loads(line)
 if count==1:
  print(json.dumps({reply!r}),flush=True)
 else:
  print(json.dumps({{'id':request['id'],'ok':True,'result':{{}}}}),flush=True)
print('received='+str(count),flush=True)
"""
    proc = subprocess.Popen(
        [sys.executable, "-u", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    try:
        channel = BrowserControlChannel(proc, startup_required=False)
        with pytest.raises(StateMismatchError):
            channel.call({"op": "sample"}, timeout=2)
        assert proc.poll() is None
        with pytest.raises(StateMismatchError):
            channel.call({"op": "role.click", "role": "button", "name": "Submit"}, timeout=2)
        proc.stdin.close()
        proc.wait(timeout=4)
        assert proc.stdout.read() == b"received=1\n"
        channel.close()
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=4)


@pytest.mark.parametrize("extra", [{}, {"session_fenced": False}])
def test_ordinary_read_rejection_keeps_healthy_worker_usable(extra):
    reply = {"id": 1, "ok": False, "indeterminate": False, **extra}
    script = f"""import sys,json
for index,line in enumerate(sys.stdin):
 request=json.loads(line)
 if index==0:
  print(json.dumps({reply!r}),flush=True)
 else:
  print(json.dumps({{'id':request['id'],'ok':True,'result':{{'usable':True}}}}),flush=True)
"""
    proc = subprocess.Popen(
        [sys.executable, "-u", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    try:
        channel = BrowserControlChannel(proc, startup_required=False)
        with pytest.raises(InvalidInputError):
            channel.call({"op": "sample"}, timeout=2)
        assert channel.call({"op": "state"}, timeout=2) == {"usable": True}
        channel.close()
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=4)


class FakeBrowserApps:
    def browser_command(self, identifier, command):
        if identifier != "a" * 32:
            raise InvalidInputError("unknown")
        return {"picker": True, "action": command["op"]}


def test_bridge_browser_command_is_authenticated_and_bounded(tmp_path):
    server = WorkspaceXServer(uuid4(), tmp_path)
    client = TestClient(create_app(server, "t" * 40, "http://localhost:3100", FakeBrowserApps()))
    endpoint = "/v1/xpra/apps/" + "a" * 32 + "/browser"
    assert client.post(endpoint, json={"op": "inspect.start"}).status_code == 401
    headers = {"Authorization": "Bearer " + "t" * 40}
    assert (
        client.post(endpoint, headers=headers, json={"op": "inspect.start"}).json()["result"][
            "picker"
        ]
        is True
    )
    assert (
        client.post(
            endpoint, headers=headers, json={"op": "inspect.start", "shell": "bash"}
        ).status_code
        == 409
    )
    assert client.post(endpoint, headers=headers, content=b"z" * 5000).status_code == 413


def test_delayed_versioned_worker_ready_is_consumed_before_first_rpc():

    from potbot.tools.xpra_browser_worker import startup_receipt

    receipt = startup_receipt("ready")
    script = f"""import json,sys,time
time.sleep(0.12)
print(json.dumps({receipt!r}),flush=True)
for line in sys.stdin:
 request=json.loads(line)
 print(json.dumps({{'id':request['id'],'ok':True,'result':{{'url':'about:blank'}}}}),flush=True)
"""
    proc = subprocess.Popen(
        [sys.executable, "-u", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    try:
        channel = BrowserControlChannel(proc)
        with pytest.raises(StateMismatchError):
            channel.call({"op": "state"})
        assert channel.confirm_startup(timeout=2) == receipt
        assert channel.call({"op": "state"}, timeout=2) == {"url": "about:blank"}
        with pytest.raises(StateMismatchError):
            channel.confirm_startup(timeout=1)
    finally:
        proc.terminate()
        proc.wait(timeout=3)


@pytest.mark.parametrize(
    "mode",
    [
        "old",
        "wrong-protocol",
        "ordinary-reply",
        "duplicate-key",
        "extra-data",
        "oversized",
        "closed",
        "supervision",
    ],
)
def test_old_or_invalid_startup_is_fenced_without_rpc(mode):
    import json

    from potbot.tools.xpra_browser_control import BrowserStartupFailure
    from potbot.tools.xpra_browser_worker import startup_receipt

    ready = startup_receipt("ready")
    frames = {
        "wrong-protocol": json.dumps({**ready, "protocol": "unknown"}),
        "ordinary-reply": '{"id":1,"ok":true,"result":{}}',
        "duplicate-key": json.dumps(ready)[:-1] + ',"phase":"ready"}',
        "extra-data": json.dumps({**ready, "data": "private token"}),
        "oversized": "x" * 513,
    }
    banner = frames.get(mode)
    script = "import sys\n"
    if mode == "closed":
        script += "raise SystemExit(0)\n"
    elif banner is not None:
        script += f"print({banner!r},flush=True)\n"
    script += "for line in sys.stdin: print('unexpected RPC',flush=True)\n"
    proc = subprocess.Popen(
        [sys.executable, "-u", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    try:
        channel = BrowserControlChannel(proc)
        with pytest.raises(BrowserStartupFailure) as failure:
            channel.confirm_startup(
                timeout=0.15 if mode == "old" else 2, healthy=lambda: mode != "supervision"
            )
        expected = (
            "timeout"
            if mode == "old"
            else "supervision_lost"
            if mode == "supervision"
            else "channel_closed"
            if mode == "closed"
            else "invalid_frame"
        )
        assert failure.value.receipt["code"] == expected
        assert "private token" not in str(failure.value) and "private token" not in repr(
            failure.value.receipt
        )
        with pytest.raises(StateMismatchError):
            channel.call({"op": "state"}, timeout=1)
        with pytest.raises(StateMismatchError):
            channel.confirm_startup(timeout=1)
        proc.stdin.close()
        proc.wait(timeout=3)
        assert b"unexpected RPC" not in proc.stdout.read()
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=3)


def test_worker_startup_failure_preserves_only_closed_safe_phase_and_errno():

    from potbot.tools.xpra_browser_control import BrowserStartupFailure
    from potbot.tools.xpra_browser_worker import startup_receipt

    receipt = startup_receipt("chromium_launch", code="os_error", errno=13)
    script = f"import json; print(json.dumps({receipt!r}),flush=True)"
    proc = subprocess.Popen(
        [sys.executable, "-u", "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    try:
        channel = BrowserControlChannel(proc)
        with pytest.raises(BrowserStartupFailure) as failure:
            channel.confirm_startup(timeout=2)
        assert failure.value.receipt == receipt
        with pytest.raises(StateMismatchError):
            channel.call({"op": "state"})
    finally:
        proc.wait(timeout=3)
