#!/usr/bin/env python3
"""Disposable native owner display acceptance fixture; no browser or network."""

from __future__ import annotations

import hashlib
import json
import os
import socket
import struct
import sys
from pathlib import Path
from uuid import uuid4

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError
from potbot.tools.native_owner_approvals import NativeOwnerScope
from potbot.tools.native_owner_cgroup import NativeOwnerCgroup
from potbot.tools.native_owner_display import NativeOwnerDisplayLease


def main() -> int:
    if os.geteuid() != 0:
        raise SystemExit("Fixture requires root-controlled synthetic resources")
    scope = NativeOwnerScope(
        WorkspaceContext(uuid4(), uuid4()),
        uuid4(),
        uuid4(),
        "a" * 64,
        "fixture.example",
        ("fixture.example",),
    )
    wrong = NativeOwnerScope(
        WorkspaceContext(scope.actor.workspace_id, uuid4()),
        scope.session,
        scope.account,
        "a" * 64,
        "fixture.example",
        ("fixture.example",),
    )
    suffix = uuid4().hex[:8]
    root = Path("/run") / ("potbot-native-owner-fixture-" + suffix)
    parent = Path("/sys/fs/cgroup") / ("potbot-native-owner-fixture-" + suffix)
    root.mkdir(mode=0o700)
    parent.mkdir(mode=0o700)
    (parent / "cgroup.subtree_control").write_text("+memory +pids")
    cgroot = parent / "potbot-native-owner"
    cgroot.mkdir(mode=0o700)
    (cgroot / "cgroup.subtree_control").write_text("+memory +pids")
    group = NativeOwnerCgroup(cgroot)
    xpra_pin = hashlib.sha256(Path("/usr/bin/xpra").read_bytes()).hexdigest()
    join_pin = hashlib.sha256(
        Path("/usr/local/libexec/potbot-cgroup-join").read_bytes()
    ).hexdigest()
    approved = [True]
    lease = NativeOwnerDisplayLease(
        scope=scope,
        operator_root=root,
        xpra_sha256=xpra_pin,
        join_sha256=join_pin,
        resources=group,
        still_approved=lambda: approved[0],
    )
    evidence = dict.fromkeys(
        (
            "start",
            "cgroup_populated",
            "unauthenticated_x11_denied",
            "wrong_owner_denied",
            "viewer_connected",
            "repeat_viewer_denied",
            "revocation_fenced",
            "viewer_closed",
            "retired",
            "authority_removed",
            "cgroup_leaf_removed",
            "cgroup_root_removed",
        ),
        False,
    )
    view = None
    cleanup = None
    protocol_test = "--protocol" in sys.argv[1:]
    if protocol_test:
        evidence.update(
            dict.fromkeys(
                (
                    "protocol_hello",
                    "fixture_window_announced",
                    "fixture_draw_received",
                    "fixture_key_verified",
                    "fixture_click_verified",
                    "fixture_app_retired",
                ),
                False,
            )
        )
    try:
        lease.start()
        evidence["start"] = lease.healthy()
        evidence["cgroup_populated"] = group.snapshot().populated
        # Unauthenticated probe is restricted to this empty fixture display.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.settimeout(2)
            probe.connect(f"/tmp/.X11-unix/X{lease.display}")
            probe.sendall(b"l\0" + struct.pack("<HHHHH", 11, 0, 0, 0, 0))
            try:
                reply = probe.recv(8)
                evidence["unauthenticated_x11_denied"] = not reply or reply[0] != 1
            except ConnectionResetError:
                evidence["unauthenticated_x11_denied"] = True
        try:
            lease.claim_viewer(wrong)
        except ScopeDeniedError:
            evidence["wrong_owner_denied"] = True
        view = lease.claim_viewer(scope)
        evidence["viewer_connected"] = view.fileno() >= 0
        try:
            lease.claim_viewer(scope)
        except ScopeDeniedError:
            evidence["repeat_viewer_denied"] = True
        if protocol_test:
            from qualify_native_owner_protocol import exercise

            cleanup = exercise(view, lease, root, evidence)
        approved[0] = False
        evidence["revocation_fenced"] = not lease.healthy()
        lease.fence_viewer()
        evidence["viewer_closed"] = view.fileno() == -1
    except Exception:
        # A failed protocol test must still exercise the exact revocation fence.
        approved[0] = False
        evidence["revocation_fenced"] = not lease.healthy()
        lease.fence_viewer()
        evidence["viewer_closed"] = view is not None and view.fileno() == -1
    finally:
        if cleanup is not None:
            cleanup()
        evidence["retired"] = lease.retire()
        evidence["viewer_closed"] = (
            evidence["viewer_closed"] and view is not None and view.fileno() == -1
        )
        evidence["authority_removed"] = not lease.authority.exists()
        evidence["cgroup_leaf_removed"] = not any(p.is_dir() for p in cgroot.iterdir())
        if evidence["cgroup_leaf_removed"]:
            cgroot.rmdir()
            parent.rmdir()
        evidence["cgroup_root_removed"] = not parent.exists()
    passed = all(value is True for value in evidence.values())
    print(
        json.dumps(
            {
                **evidence,
                "fixture_only": True,
                "external_requests": 0,
                "no_browser_or_account": True,
                "failure_phase": lease.failure_phase,
                "xpra_sha256": xpra_pin,
                "join_sha256": join_pin,
                "passed": passed,
                "production_qualified": False,
            },
            sort_keys=True,
        ),
        flush=True,
    )
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
