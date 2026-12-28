"""Xpra browser readiness requires matching display credentials, not just a socket."""

import os
import struct
from types import SimpleNamespace

import pytest

from potbot.tools import xpra_seamless as module


def test_scoped_launch_carries_only_operator_owned_display_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(module.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setenv("UNRELATED_SECRET", "test-only")
    session = module.XpraSeamlessSession(tmp_path, ":411", tmp_path / "authority")
    explicit = [arg for arg in session.command() if arg.startswith("--env=")]
    assert explicit == [
        f"--env=HOME={tmp_path}",
        "--env=DISPLAY=:411",
        f"--env=XAUTHORITY={session.authority}",
        f"--env=XDG_RUNTIME_DIR={session.runtime_dir}",
    ]
    assert "test-only" not in repr(session.command())


def record(family, display=b"411", cookie=b"a" * 16):
    fields = (b"fixture", display, b"MIT-MAGIC-COOKIE-1", cookie)
    return struct.pack("!H", family) + b"".join(
        struct.pack("!H", len(field)) + field for field in fields
    )


@pytest.mark.skipif(os.name != "posix", reason="real Linux authority ownership")
@pytest.mark.parametrize("suffix", [record(65535, b"412"), record(256), b"\x00"])
def test_authority_rejects_foreign_duplicate_or_truncated_records(tmp_path, suffix):
    auth = tmp_path / "authority"
    auth.write_bytes(record(256) + suffix)
    auth.chmod(0o600)
    session = module.XpraSeamlessSession(tmp_path, ":411", auth)
    with pytest.raises(module.XpraSessionError, match="authority records are invalid"):
        session._display_authority_records()


@pytest.mark.parametrize("status, transient", [(1, False), (0, False), (1, True)])
def test_readiness_updates_stale_cookie_and_verifies_setup_reply(
    tmp_path, monkeypatch, status, transient
):
    monkeypatch.setattr(module.os, "getuid", lambda: 1000, raising=False)
    session = module.XpraSeamlessSession(tmp_path, ":411", tmp_path / "authority")
    local = (b"fixture", b"411", b"MIT-MAGIC-COOKIE-1", b"a" * 16)
    old = (*local[:3], b"b" * 16)
    staged = [local, old]
    monkeypatch.setattr(session, "_display_authority_records", lambda: tuple(staged))
    calls = []

    def merge(argv, **kwargs):
        calls.append("merge")
        assert argv == ["/usr/bin/xauth", "-f", str(session.authority), "nmerge", "-"]
        assert kwargs["input"].startswith(b"ffff ") and local[3].hex().encode() in kwargs["input"]
        staged[1] = local
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(module.subprocess, "run", merge)
    metadata = SimpleNamespace(st_mode=0o140600, st_uid=1000, st_ino=1, st_dev=2)

    class Endpoint:
        def lstat(self):
            return metadata

        def __fspath__(self):
            return "/tmp/.X11-unix/X411"

    monkeypatch.setattr(module.XpraSeamlessSession, "x_socket", property(lambda _: Endpoint()))

    class Probe:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def settimeout(self, timeout):
            assert 0 < timeout <= 2

        def connect(self, path):
            assert path == "/tmp/.X11-unix/X411"
            if transient and "busy" not in calls:
                calls.append("busy")
                raise TimeoutError

        def sendall(self, setup):
            assert setup.startswith(b"l\0") and setup.endswith(local[3])
            calls.append("setup")

        def recv(self, size):
            assert size == 8
            return bytes([status]) + b"\0" * 7

    monkeypatch.setattr(module.socket, "AF_UNIX", 1, raising=False)
    monkeypatch.setattr(module.socket, "socket", lambda *_: Probe())
    if status == 1:
        session._confirm_display_authority()
    else:
        with pytest.raises(module.XpraSessionError, match="authentication was not confirmed"):
            session._confirm_display_authority()
    assert calls == (["merge", "busy", "setup"] if transient else ["merge", "setup"])


@pytest.mark.skipif(os.name != "posix", reason="Unix socket readiness fixture")
def test_overloaded_protocol_socket_is_never_considered_stale(monkeypatch, tmp_path):
    class Probe:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def settimeout(self, _):
            pass

        def connect(self, _):
            raise TimeoutError

    monkeypatch.setattr(module.socket, "socket", lambda *_: Probe())
    path = tmp_path / "socket"
    assert not module.XpraSeamlessSession._protocol_accepting(path, startup=True)
    with pytest.raises(TimeoutError):
        module.XpraSeamlessSession._protocol_accepting(path)
