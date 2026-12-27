"""Narrow managed WSL native-owner broker startup.

Only an explicitly provisioned, root-owned policy for the selected workspace
is accepted. The per-start Windows approval key arrives once on the parent's
private stdin, never in argv or environment. EOF fences the controller scope.
No root policy or image pin is created by this module.
"""

from __future__ import annotations

import argparse
import json
import os
import pwd
import re
import select
import signal
import socket
import stat
import sys
import threading
from pathlib import Path
from uuid import UUID

from potbot.domain.errors import ScopeDeniedError
from potbot.tools.native_owner_broker_service import (
    _private_file,
    _unique,
    load_host_configuration,
    root_listener,
)
from potbot.tools.native_owner_factory import _protected_root
from potbot.tools.native_owner_operator_channel import NativeOwnerOperatorSession

POLICY_ROOT = Path("/etc/potbot/native-owner")
RUNTIME_ROOT = Path("/run")
CGROUP_ROOT = Path("/sys/fs/cgroup")


def managed_paths(workspace: UUID) -> tuple[Path, Path, Path, Path, Path]:
    root = RUNTIME_ROOT / f"potbot-native-owner-{workspace.hex}"
    return (
        POLICY_ROOT / workspace.hex / "host-policy.json",
        root,
        root / "controller" / "controller.sock",
        root / "private" / "approval-key",
        CGROUP_ROOT / f"potbot-native-owner-{workspace.hex}",
    )


def socket_path(workspace: UUID) -> str:
    return str(managed_paths(workspace)[2])


def read_parent_key(fd: int, *, timeout: float = 10.0) -> str:
    """Exactly one bounded ASCII key line; no subsequent command channel."""
    import time

    deadline = time.monotonic() + timeout
    raw = bytearray()
    while len(raw) <= 129 and time.monotonic() < deadline:
        ready, _, _ = select.select([fd], [], [], max(0, deadline - time.monotonic()))
        if not ready:
            break
        chunk = os.read(fd, 1)
        if not chunk:
            break
        if chunk == b"\n":
            value = raw.decode("ascii")
            if re.fullmatch(r"[A-Za-z0-9_-]{43,128}", value):
                return value
            break
        raw.extend(chunk)
    raise ScopeDeniedError("Native owner managed key missing or invalid")


def _policy(workspace: UUID, principal: UUID):
    policy, root, endpoint, key, cgroup = managed_paths(workspace)
    obj = json.loads(_private_file(policy, 16384), object_pairs_hook=_unique)
    ident = pwd.getpwnam("synoperator")
    if (
        type(obj) is not dict
        or obj.get("workspaceId") != str(workspace)
        or obj.get("principalId") != str(principal)
        or obj.get("controllerUid") != ident.pw_uid
        or obj.get("controllerGid") != ident.pw_gid
        or obj.get("socket") != str(endpoint)
        or obj.get("approvalKeyFile") != str(key)
        or obj.get("displayRoot") != str(root / "private" / "display")
        or obj.get("cgroupRoot") != str(cgroup / "potbot-native-owner")
    ):
        raise ScopeDeniedError("Managed native owner policy scope differs")
    return policy, root, endpoint, key, cgroup, ident.pw_gid


def _mkdir(path: Path, mode: int, gid: int = 0):
    path.mkdir(mode=mode)
    os.chown(path, 0, gid)
    path.chmod(mode)


def _write_key(path: Path, value: str):
    with os.fdopen(
        os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600),
        "wb",
    ) as f:
        f.write(value.encode("ascii"))
    path.chmod(0o600)


def run(workspace: UUID, principal: UUID, fd: int = 0) -> int:
    """One admitted controller generation. Stale scope blocks replacement."""
    if os.geteuid() != 0 or not sys.flags.isolated:
        raise ScopeDeniedError("Managed native owner broker requires isolated host root")
    source = Path(__file__).resolve(strict=True).parents[3]
    _protected_root(source, private=False)
    policy, root, endpoint, key, cgroup, gid = _policy(workspace, principal)
    value = read_parent_key(fd)
    _protected_root(RUNTIME_ROOT, private=False)
    _protected_root(CGROUP_ROOT, private=False)
    # No preexisting root or cgroup is silently removed or reused.
    _mkdir(root, 0o755)
    allocated = [root]
    safe_cleanup = True
    active = None
    session = None
    stopping = threading.Event()
    try:
        for path, mode, group in (
            (root / "private", 0o700, 0),
            (root / "private" / "display", 0o700, 0),
            (root / "controller", 0o750, gid),
        ):
            _mkdir(path, mode, group)
            allocated.append(path)
        _write_key(key, value)
        _mkdir(cgroup, 0o700)
        allocated.append(cgroup)
        (cgroup / "cgroup.subtree_control").write_text("+memory +pids", encoding="ascii")
        leaf_parent = cgroup / "potbot-native-owner"
        _mkdir(leaf_parent, 0o700)
        allocated.append(leaf_parent)
        (leaf_parent / "cgroup.subtree_control").write_text("+memory +pids", encoding="ascii")
        path, uid, actual_gid, owner, actual_key, factory = load_host_configuration(policy)
        if (
            path != endpoint
            or actual_gid != gid
            or owner.workspace_id != workspace
            or owner.principal_id != principal
            or actual_key != value
        ):
            raise ScopeDeniedError("Managed native owner broker scope changed")

        # Parent or signal loss immediately shuts down the exact controller
        # socket; the operator session owns all revocation and retirement.
        def stop(*_args):
            stopping.set()
            if active is not None:
                try:
                    active.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        def watch():
            while not stopping.is_set():
                try:
                    readable, _, _ = select.select([fd], [], [], 0.2)
                    if readable:
                        os.read(fd, 1)  # EOF or any unexpected bytes fence the entire generation.
                        stop()
                except (OSError, ValueError):
                    stop()

        watcher = threading.Thread(target=watch, daemon=True, name="native-owner-parent-lifetime")
        signals = {sig: signal.signal(sig, stop) for sig in (signal.SIGTERM, signal.SIGINT)}
        try:
            with root_listener(endpoint, gid) as listener:
                listener.settimeout(0.2)
                watcher.start()
                print("POTBOT_NATIVE_OWNER_BROKER_READY", flush=True)
                while not stopping.is_set():
                    try:
                        active, _ = listener.accept()
                        break
                    except TimeoutError:
                        continue
                if active is not None:
                    if stopping.is_set():
                        active.close()
                    else:
                        session = NativeOwnerOperatorSession(
                            owner, factory, controller_uid=uid, approval_key=value
                        )
                        session.serve(active)
                        # Every attempted reservation must have a confirmed retirement.
                        safe_cleanup = all(
                            r._retirement is True for r in factory._reservations.values()
                        ) and all(
                            lifecycle._cleanup is True
                            for lifecycle in session.authority._lifecycles.values()
                        )
            return 0 if safe_cleanup else 1
        finally:
            stop()
            watcher.join(timeout=1)
            for sig, handler in signals.items():
                signal.signal(sig, handler)
    except BaseException:
        # Never assert a new generation's safety after an uncertain runtime dispatch.
        if session is not None:
            safe_cleanup = False
        raise
    finally:
        # Only remove the exact one-time key and known empty directories. On
        # incomplete retirement the retained root/cgroup blocks future startup.
        try:
            info = key.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_uid == 0:
                key.unlink()
        except FileNotFoundError:
            pass
        if safe_cleanup:
            for path in reversed(allocated):
                try:
                    path.rmdir()
                except OSError:
                    safe_cleanup = False
                    break
        if not safe_cleanup:
            print("POTBOT_NATIVE_OWNER_BROKER_RECOVERY_REQUIRED", file=sys.stderr, flush=True)
            raise ScopeDeniedError("Native owner broker retirement requires host reconciliation")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace-id", required=True, type=UUID)
    parser.add_argument("--principal-id", required=True, type=UUID)
    args = parser.parse_args()
    try:
        return run(args.workspace_id, args.principal_id)
    except Exception:
        print("POTBOT_NATIVE_OWNER_BROKER_UNAVAILABLE", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
