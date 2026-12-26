"""One-shot owner launch contract and no-control-channel tests."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools import native_owner_browser_worker as worker
from potbot.tools.isolation import _seccomp_fd

SESSION = uuid4().hex
TOKEN = "private_fixture_" + "a" * 32


def envelope(**changes):
    return {
        "mode": "owner-native-connect-v1",
        "ownerOnly": True,
        "sessionId": SESSION,
        "primaryHost": "fixture.example",
        "hosts": ["fixture.example", "idp.example"],
        "expiresUnix": time.time() + 90,
        "parentNetDevice": 1,
        "parentNetInode": 2,
        "gatewayToken": TOKEN,
        "url": "https://fixture.example/signin/",
        **changes,
    }


def parse(**changes):
    return worker.parse_owner_launch(json.dumps(envelope(**changes)).encode() + b"\n")


def test_owner_only_scope_and_no_token_in_repr():
    launch = parse()
    assert launch.grant.session_id.hex == SESSION
    assert launch.grant.hosts == ("fixture.example", "idp.example")
    assert launch.host_identity == (1, 2)
    assert TOKEN not in repr(launch)


@pytest.mark.parametrize(
    "changes",
    [
        {"mode": "distrokid-google-v1"},
        {"ownerOnly": False},
        {"ownerOnly": 1},
        {"sessionId": "not-a-session"},
        {"hosts": ["idp.example"]},
        {"hosts": ["fixture.example", "fixture.example"]},
        {"gatewayToken": "short"},
        {"parentNetDevice": 0},
        {"parentNetInode": True},
        {"url": "https://fixture.example/signin/?oauth=secret"},
        {"url": "https://idp.example/"},
        {"argv": ["/bin/sh"]},
        {"env": {"PASSWORD": "secret"}},
        {"expiresUnix": 1},
        {"expiresUnix": float("nan")},
    ],
)
def test_invalid_owner_envelope_rejected(changes):
    with pytest.raises((ValueError, RuntimeError)):
        parse(**changes)


def test_no_second_command_or_unbounded_envelope():
    raw = json.dumps(envelope()).encode()
    with pytest.raises(ValueError):
        worker.parse_owner_launch(raw)
    with pytest.raises(ValueError):
        worker.parse_owner_launch(raw + b"\n{}\n")
    with pytest.raises(ValueError):
        worker.parse_owner_launch(b"x" * 4097 + b"\n")
    with pytest.raises(ValueError):
        worker.parse_owner_launch(raw[:-1] + b',"ownerOnly":true}\n')


def test_native_profile_is_separate():
    with pytest.raises(CapabilityUnavailableError, match="distinct owner IPC profile"):
        _seccomp_fd(private_owner_chromium_nested=True)
    with pytest.raises(CapabilityUnavailableError, match="distinct owner IPC profile"):
        _seccomp_fd(private_browser_unix=True, private_owner_chromium_nested=True)
    with pytest.raises(CapabilityUnavailableError, match="must not be combined"):
        _seccomp_fd(private_owner_browser_ipc=True, private_browser_unix=True)
    with pytest.raises(CapabilityUnavailableError, match="must not be combined"):
        _seccomp_fd(private_owner_browser_ipc=True, private_model_ipc=True)


@pytest.mark.parametrize(
    "mounts,expected",
    [
        ("1 0 0:1 / / ro - ext4 /dev/root ro\n2 1 0:2 / /home rw - tmpfs tmpfs rw", True),
        (
            "1 0 0:1 / / ro - ext4 /dev/root ro\n2 1 0:2 / /home rw - tmpfs tmpfs rw\n3 2 0:3 / /home/.tmp rw - ext4 /dev/other rw",
            False,
        ),
        (
            "1 0 0:1 / / ro - ext4 /dev/root ro\n2 1 0:2 / /home/.tmp rw - tmpfs tmpfs rw\n3 2 0:3 / /home/.tmp/.potbot-owner-browser rw - ext4 /dev/other rw",
            False,
        ),
        ("1 0 0:1 / / rw - tmpfs tmpfs rw", False),
    ],
)
def test_profile_mount_requires_exact_private_tmpfs(monkeypatch, mounts, expected):
    monkeypatch.setattr(Path, "read_text", lambda *_args, **_kwargs: mounts)
    assert worker._private_tmpfs() is expected


def test_browser_child_has_no_control_channel_or_bearer(monkeypatch):
    launch = parse()
    calls = []
    monkeypatch.setattr(worker, "require_owner_runtime", lambda _launch: ":100")
    profile = worker._PROFILE_ROOT / SESSION
    monkeypatch.setattr(worker, "fresh_profile", lambda _grant: profile)

    class FakeProxy:
        port = 33333

        def __init__(self, *_args):
            pass

        def start(self):
            calls.append("proxy-start")

        def close(self):
            calls.append("proxy-close")

    class FakeProcess:
        returncode = 0
        count = 0

        def poll(self):
            self.count += 1
            return None if self.count == 1 else 0

    def launch_child(argv, **kwargs):
        calls.append((argv, kwargs))
        return FakeProcess()

    monkeypatch.setattr(worker, "NativeOwnerProxy", FakeProxy)
    monkeypatch.setattr(worker.subprocess, "Popen", launch_child)
    assert worker.run_owner_browser(launch, threading.Event()) == 0
    assert calls[0] == "proxy-start" and calls[-1] == "proxy-close"
    argv, kwargs = calls[1]
    assert argv[0] == "/usr/bin/chromium"
    assert "--proxy-server=http://127.0.0.1:33333" in argv
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.DEVNULL
    assert kwargs["close_fds"] is True
    assert kwargs["env"]["HOME"] == str(profile)
    assert TOKEN not in repr(argv) and TOKEN not in repr(kwargs)
    assert not any(
        x.startswith(("--remote-debugging", "--no-sandbox", "--ignore-certificate")) for x in argv
    )


def test_no_launch_if_runtime_proof_fails(monkeypatch):
    def denied(_):
        raise ValueError("test runtime rejection")

    monkeypatch.setattr(worker, "require_owner_runtime", denied)
    monkeypatch.setattr(
        worker.subprocess, "Popen", lambda *_a, **_k: pytest.fail("browser launched")
    )
    with pytest.raises(ValueError, match="test runtime rejection"):
        worker.run_owner_browser(parse(), threading.Event())
