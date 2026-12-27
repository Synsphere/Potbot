"""Explicit host-only entry point for a single native owner controller.

Deploy only from a trusted, root-owned Potbot installation. There is no
automatic service or policy generation and no workspace/agent RPC to this
entry point. A controller disconnect ends this broker instance; replacement
requires the host to independently establish clean retirement.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import pwd
import re
import signal
import socket
import sqlite3
import stat
from pathlib import Path
from uuid import UUID, uuid4

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError
from potbot.tools.native_owner_approvals import NativeOwnerScope
from potbot.tools.native_owner_factory import QualifiedNativeOwnerRuntimeFactory, _protected_root
from potbot.tools.native_owner_operator_channel import NativeOwnerOperatorSession
from potbot.tools.shared_workspace_isolation import SharedWorkspaceRuntime
from potbot.tools.workspace_concurrency import WorkspaceLeaseLedger


def _private_file(path: Path, maximum: int) -> bytes:
    _protected_root(path.parent, private=True)
    if path.resolve(strict=True) != path:
        raise ScopeDeniedError("Native owner host file redirected")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_size > maximum
        ):
            raise ScopeDeniedError("Native owner host file custody denied")
        data = f.read(maximum + 1)
        if not data or len(data) > maximum:
            raise ScopeDeniedError("Native owner host file size denied")
        return data


def _unique(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("duplicate field")
    return row


class _RootReadOnlyLedger(WorkspaceLeaseLedger):
    """Existing root-custodied authoritative pin ledger; never initialize or write it."""

    def __init__(self, path: Path, *, workspace_home: Path):
        _protected_root(path.parent, private=True)
        if path.resolve(strict=True) != path or path.is_relative_to(workspace_home):
            raise ScopeDeniedError("Native owner ledger redirected")
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ScopeDeniedError("Native owner ledger custody denied")
        self.path, self.home = path, workspace_home

    @contextlib.contextmanager
    def _connect(self):
        # The private directory is root-owned, so a controller cannot exchange
        # database or WAL paths while SQLite reads the exact live host pin.
        db = sqlite3.connect(
            self.path.as_uri() + "?mode=ro", uri=True, timeout=5, isolation_level=None
        )
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            yield db
        finally:
            db.close()


@contextlib.contextmanager
def root_listener(path: Path, gid: int):
    """Create only a new exact protected socket; never unlink an existing node."""
    if (
        os.geteuid() != 0
        or type(gid) is not int
        or gid <= 0
        or not path.is_absolute()
        or not path.is_relative_to(Path("/run"))
    ):
        raise ScopeDeniedError("Native owner broker listener requires root host runtime")
    _protected_root(path.parent, private=False)
    parent = path.parent.lstat()
    if path.parent == Path("/run") or parent.st_gid != gid or stat.S_IMODE(parent.st_mode) != 0o750:
        raise ScopeDeniedError("Native owner broker directory must be root:controller 0750")
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    identity = None
    try:
        listener.bind(str(path))
        info = path.lstat()
        identity = (info.st_dev, info.st_ino)
        os.chown(path, 0, gid)
        path.chmod(0o660)
        listener.listen(1)
        yield listener
    finally:
        listener.close()
        if identity is not None:
            try:
                info = path.lstat()
                if (
                    (info.st_dev, info.st_ino) == identity
                    and stat.S_ISSOCK(info.st_mode)
                    and info.st_uid == 0
                ):
                    path.unlink()
            except FileNotFoundError:
                pass


def load_host_configuration(path: Path):
    """No paths or credentials come from the unprivileged controller."""
    if os.geteuid() != 0:
        raise ScopeDeniedError("Native owner broker is host-root only")
    raw = json.loads(_private_file(path, 16384), object_pairs_hook=_unique)
    fields = {
        "workspaceId",
        "principalId",
        "controllerUid",
        "controllerGid",
        "approvalKeyFile",
        "socket",
        "ledger",
        "runtime",
        "displayRoot",
        "cgroupRoot",
        "qualification",
        "qualificationSha256",
        "joinSha256",
        "xpraSha256",
    }
    if type(raw) is not dict or set(raw) != fields:
        raise ScopeDeniedError("Native owner host configuration malformed")
    uid, gid = raw["controllerUid"], raw["controllerGid"]
    if (
        type(uid) is not int
        or type(gid) is not int
        or uid <= 0
        or gid <= 0
        or pwd.getpwuid(uid).pw_gid != gid
    ):
        raise ScopeDeniedError("Native owner controller identity denied")
    key = _private_file(Path(raw["approvalKeyFile"]), 256).decode("ascii").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", key):
        raise ScopeDeniedError("Native owner broker key invalid")
    owner = WorkspaceContext(UUID(raw["workspaceId"]), UUID(raw["principalId"]))
    obj = raw["runtime"]
    if type(obj) is not dict or set(obj) != {
        "imageDigest",
        "qualificationSha256",
        "rootfs",
        "home",
    }:
        raise ScopeDeniedError("Native owner host runtime malformed")
    rootfs, home = Path(obj["rootfs"]), Path(obj["home"])
    _protected_root(rootfs, private=False)
    if (
        not home.is_absolute()
        or home.resolve(strict=True) != home
        or not home.is_dir()
        or home == Path("/")
    ):
        raise ScopeDeniedError("Native owner workspace home invalid")
    runtime = SharedWorkspaceRuntime(
        image_digest=obj["imageDigest"],
        qualification_sha256=obj["qualificationSha256"],
        rootfs=rootfs,
        home=home,
    )
    ledger = _RootReadOnlyLedger(Path(raw["ledger"]), workspace_home=home)
    factory = QualifiedNativeOwnerRuntimeFactory(
        owner=owner,
        runtime=runtime,
        ledger=ledger,
        display_root=Path(raw["displayRoot"]),
        cgroup_root=Path(raw["cgroupRoot"]),
        qualification=Path(raw["qualification"]),
        qualification_sha256=raw["qualificationSha256"],
        join_sha256=raw["joinSha256"],
        xpra_sha256=raw["xpraSha256"],
    )
    # Deliberately perform the exact factory gate before listening, with a
    # non-dispatched synthetic scope. An actual request repeats qualification.
    factory.require_qualified(
        NativeOwnerScope(owner, uuid4(), uuid4(), "0" * 64, "fixture.invalid", ("fixture.invalid",))
    )
    return Path(raw["socket"]), uid, gid, owner, key, factory


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host-policy", required=True, type=Path)
    args = parser.parse_args()
    path, uid, gid, owner, key, factory = load_host_configuration(args.host_policy)
    with root_listener(path, gid) as listener:
        active: socket.socket | None = None
        stopping = False

        def stop(_sig, _frame):
            nonlocal stopping
            stopping = True
            try:
                if active is None:
                    listener.close()
                else:
                    active.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        old = {sig: signal.signal(sig, stop) for sig in (signal.SIGTERM, signal.SIGINT)}
        try:
            active, _ = listener.accept()
            if stopping:
                active.close()
                return 1
            NativeOwnerOperatorSession(owner, factory, controller_uid=uid, approval_key=key).serve(
                active
            )
        except OSError:
            if not stopping:
                raise
        finally:
            for sig, handler in old.items():
                signal.signal(sig, handler)
    # Never silently accept a replacement controller after uncertain scope
    # retirement. Host supervision must establish cleanup before restart.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
