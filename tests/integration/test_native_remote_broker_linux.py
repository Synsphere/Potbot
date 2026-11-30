"""Actual local UID/GID socket boundary; route and target authority are fixtures."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import potbot
from potbot.domain.auth import WorkspaceContext
from potbot.syn_release.native_client import native_client
from potbot.syn_release.remote_broker import NativeRouteOwner
from tests.integration.test_native_remote_linux import native as native
from tests.test_remote_execution import remote_effect as remote_effect

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or os.environ.get("POTBOT_NATIVE_REMOTE_CI") != "1",
    reason="Requires the explicit disposable Root CI host and independent native account",
)

CLIENT = """
import json, socket, sys
from types import SimpleNamespace
from uuid import UUID
from potbot.domain.auth import WorkspaceContext
from potbot.syn_release.native_client import native_client
from potbot.syn_release.remote_broker import NativeRouteProxy, PROFILE
selected = json.load(sys.stdin)
context = WorkspaceContext(UUID(selected['workspace']), UUID(selected['principal']))
profile = SimpleNamespace(context=context, sha256=selected['sha256'], value=selected['value'])
try:
    if selected['raw']:
        protocol = native_client('operator_protocol')
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(3)
            channel.connect(profile.value['broker_socket'])
            protocol.send(channel, {'profile': PROFILE, 'nonce': '12'*32,
                'profileSha256': profile.sha256, 'workspaceId': str(context.workspace_id),
                'principalId': str(context.principal_id), 'operation': 'call',
                'params': {'method': 'apps.list', 'params': {}}})
            result = protocol.receive(channel)
            accepted = result['ok'] is True
    else:
        accepted = NativeRouteProxy(profile).call('apps.list', {}).result == {'fixture': True}
except Exception:
    accepted = False
print(json.dumps({'accepted': accepted}))
"""


def test_actual_nonroot_api_peer_exact_scope_and_fresh_revocation(native):
    _executor, _effect, project, user, authority, grant = native
    assert os.getuid() == 0 and os.environ.get("GITHUB_ACTIONS") == "true"
    # Only these two exact public Python packages are staged. The runner home,
    # interpreter cache and installed environments keep their original modes.
    sources = project.parent / "public-api-source"
    sources.mkdir(mode=0o755)
    sources.chmod(0o755)
    packages = (
        Path(potbot.__file__).parent,
        Path(native_client("operator_protocol").__file__).parent,
    )
    count = total = 0
    for package in packages:
        for current, directories, files in os.walk(package):
            generated = {
                "__pycache__",
                ".cache",
                ".tmp",
                ".pytest_cache",
                ".mypy_cache",
                ".ruff_cache",
                ".venv",
                "venv",
                "node_modules",
                ".pnpm-store",
                ".uv-cache",
                ".git",
                "build",
                "dist",
                "target",
                "obj",
            }
            directories[:] = [name for name in directories if name not in generated]
            assert not any((Path(current) / name).is_symlink() for name in directories)
            target = sources / package.name / Path(current).relative_to(package)
            target.mkdir(mode=0o755, parents=True, exist_ok=True)
            target.chmod(0o755)
            for name in files:
                if not name.endswith(".py"):
                    continue
                original = Path(current) / name
                assert not original.is_symlink() and original.stat().st_size <= 1024**2
                raw = original.read_bytes()
                count += 1
                total += len(raw)
                assert count <= 2048 and total <= 32 * 1024**2
                destination = target / name
                destination.write_bytes(raw)
                destination.chmod(0o644)
                assert (
                    hashlib.sha256(destination.read_bytes()).digest()
                    == hashlib.sha256(raw).digest()
                )
    directory = project.parent / "api-broker"
    directory.mkdir(mode=0o710)
    os.chown(directory, 0, user.pw_gid)
    directory.chmod(0o710)
    profile = SimpleNamespace(
        context=WorkspaceContext(authority.source_workspace_id, grant.principal_id),
        sha256="ab" * 32,
        value={
            "broker_socket": str(directory / "route.sock"),
            "broker_client": {"uid": user.pw_uid, "gid": user.pw_gid},
        },
    )
    owner = NativeRouteOwner(profile, lambda: grant)
    seen = []

    def call(method, params):
        seen.append(method)
        return SimpleNamespace(result={"fixture": True})

    owner.route = SimpleNamespace(
        last_proof={"expiresAt": (datetime.now(UTC) + timedelta(minutes=2)).isoformat()},
        call=call,
    )
    stopped, ready = threading.Event(), threading.Event()
    errors = []

    def serve():
        try:
            owner.serve(stopped, ready.set)
        except BaseException as error:
            errors.append(type(error).__name__)
            ready.set()

    thread = threading.Thread(target=serve)
    thread.start()

    def child(uid, gid, *, raw=False, profile_sha256=profile.sha256):
        payload = {
            "workspace": str(profile.context.workspace_id),
            "principal": str(profile.context.principal_id),
            "sha256": profile_sha256,
            "value": profile.value,
            "raw": raw,
        }
        result = subprocess.run(
            ["/usr/bin/python3", "-B", "-c", CLIENT],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=8,
            check=False,
            cwd="/",
            env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(sources)},
            user=uid,
            group=gid,
            extra_groups=[],
        )
        assert result.returncode == 0, result.stderr.splitlines()[-1:]
        return json.loads(result.stdout)["accepted"]

    try:
        assert ready.wait(5) and not errors
        assert child(user.pw_uid, user.pw_gid) is True
        assert seen == ["apps.list"]
        # Bypass the proxy's own guard: group membership alone must still fail
        # at the actual Root receiver's SO_PEERCRED check.
        foreign_uid = 65534 if user.pw_uid != 65534 else 65533
        assert child(foreign_uid, user.pw_gid, raw=True) is False
        assert child(user.pw_uid, 0, raw=True) is False
        assert child(user.pw_uid, user.pw_gid, raw=True, profile_sha256="cd" * 32) is False
        assert seen == ["apps.list"]
        revoked = replace(grant, revision=2, revocation_generation=2, revoked=True)
        owner.current_grant = lambda: revoked
        assert child(user.pw_uid, user.pw_gid) is False
        assert seen == ["apps.list", "authority.update"]
    finally:
        stopped.set()
        thread.join(timeout=5)
        assert not thread.is_alive() and not errors
    assert not Path(profile.value["broker_socket"]).exists()
