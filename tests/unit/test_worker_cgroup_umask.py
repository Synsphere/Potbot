"""Real directory permissions with accounting doubles; no kernel cgroup is used."""

from __future__ import annotations

import os
import stat
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.tools import worker_telemetry as module

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX umask and directory descriptors")


@pytest.mark.parametrize("mask", [0o077, 0o027, 0o022])
def test_worker_cgroup_remains_auditor_readable_and_audit_stays_private(
    mask, monkeypatch, tmp_path
):
    audit, cgroups = tmp_path / "audit", tmp_path / "cgroups"
    audit.mkdir(mode=0o700)
    cgroups.mkdir()
    config = SimpleNamespace(audit_root=audit, cgroup_root=cgroups, scoped_taskstats=None)
    monkeypatch.setattr(module, "_cgroup_usage", lambda _path: {})
    old = os.umask(mask)
    try:
        session = module.WorkerMonitorSession(config, uuid4(), uuid4(), "a" * 64)
    finally:
        os.umask(old)
    assert stat.S_IMODE(session.cgroup.stat().st_mode) == 0o755
    assert stat.S_IMODE(session.path.stat().st_mode) == 0o700
    assert stat.S_IMODE((session.path / "identity.json").stat().st_mode) == 0o600


def test_scoped_preflight_preserves_auditor_traversal_under_private_umask(monkeypatch, tmp_path):
    endpoint = tmp_path / "launcher.sock"
    observed = []
    config = SimpleNamespace(
        cgroup_root=tmp_path,
        scoped_launcher=endpoint,
        cgroup_join_sha256="a" * 64,
    )
    monkeypatch.setattr(
        module.WorkerMonitorConfig,
        "from_environment",
        classmethod(lambda _cls, **_options: config),
    )
    monkeypatch.setattr(module, "_cgroup_usage", lambda _path: {})

    class Launch:
        collector = SimpleNamespace(close=lambda: None)

        def __init__(self, _endpoint, _worker, *, probe):
            assert probe

        def confirm_probe(self, leaf, digest):
            observed.append(stat.S_IMODE(leaf.stat().st_mode))
            assert digest == "a" * 64

        def close(self):
            pass

    monkeypatch.setattr(module, "ScopedWorkerLaunch", Launch)
    old = os.umask(0o077)
    try:
        module.qualify_scoped_worker(endpoint)
    finally:
        os.umask(old)
    assert observed == [0o755]
    assert not list(tmp_path.iterdir())
