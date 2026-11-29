from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from potbot.domain.errors import StateMismatchError
from potbot.syn_release import windows_custody


@pytest.mark.skipif(windows_custody.os.name != "nt", reason="Windows host deployment")
def test_independent_deployment_does_not_quiesce_existing_authority(tmp_path, monkeypatch):
    deployment = uuid4()
    calls = []
    manager = SimpleNamespace(root=tmp_path)

    def prepare(root: Path):
        calls.append(root)
        raise RuntimeError("stop before native process launch")

    def quiesce(_manager):
        pytest.fail("a separate vault must not stop the existing authority")

    monkeypatch.setattr(windows_custody, "_quiesce_windows_lifetime", quiesce)
    monkeypatch.setattr(windows_custody, "prepare_windows_host_custody", prepare)
    with pytest.raises(RuntimeError, match="stop before native process launch"):
        with windows_custody.windows_host_custody(manager, deployment_id=deployment):
            pytest.fail("preparation was deliberately stopped")
    assert calls == [tmp_path]
    assert (tmp_path / "deployments" / deployment.hex).is_dir()
    assert not (tmp_path / "vault").exists()


@pytest.mark.skipif(windows_custody.os.name != "nt", reason="Windows host deployment")
@pytest.mark.parametrize("invalid", [UUID(int=0), "19f0115b-9196-45aa-97b6-e8d8fd1162d8"])
def test_independent_deployment_rejects_ambiguous_identity(tmp_path, monkeypatch, invalid):
    monkeypatch.setattr(
        windows_custody,
        "_quiesce_windows_lifetime",
        lambda _manager: pytest.fail("invalid identity must not stop an authority"),
    )
    with pytest.raises(StateMismatchError, match="nonzero deployment UUID"):
        with windows_custody.windows_host_custody(
            SimpleNamespace(root=tmp_path), deployment_id=invalid
        ):
            pytest.fail("invalid deployment identity was admitted")


@pytest.mark.skipif(windows_custody.os.name != "nt", reason="Windows host deployment")
def test_default_custody_retains_existing_quiesce_contract(tmp_path, monkeypatch):
    calls = []

    def quiesce(manager):
        calls.append(manager.root)
        raise RuntimeError("existing authority handoff")

    monkeypatch.setattr(windows_custody, "_quiesce_windows_lifetime", quiesce)
    with pytest.raises(RuntimeError, match="existing authority handoff"):
        with windows_custody.windows_host_custody(SimpleNamespace(root=tmp_path)):
            pytest.fail("handoff was deliberately stopped")
    assert calls == [tmp_path]
