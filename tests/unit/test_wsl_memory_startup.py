import os
from types import SimpleNamespace

import pytest


@pytest.mark.skipif(os.name != "nt", reason="Windows first-setup entry point")
@pytest.mark.parametrize("opt_in", [False, True])
def test_first_setup_configures_memory_only_when_requested(tmp_path, monkeypatch, opt_in):
    from potbot import windows_core_runtime as core
    from potbot.syn_release import host, wsl_memory

    events = []
    monkeypatch.delenv("POTBOT_WSL_MEMORY_DEFAULT", raising=False)
    if opt_in:
        monkeypatch.setenv("POTBOT_WSL_MEMORY_DEFAULT", "1")

    class StopBeforeBoot(Exception):
        pass

    def setup():
        events.append("setup")
        raise StopBeforeBoot

    manager = SimpleNamespace(setup=setup)
    monkeypatch.setattr(core, "project_root", lambda: tmp_path)
    monkeypatch.setattr(core, "_source_files", lambda root: [])
    monkeypatch.setattr(core, "_source_digest", lambda root, files: "a" * 64)
    monkeypatch.setattr(core, "_sandbox_image_source", lambda root: "b" * 40)
    monkeypatch.setattr(host, "WslOperatorHost", lambda: manager)

    def memory(selected, *, receipt):
        assert selected is manager
        assert receipt == tmp_path / ".potbot/service/wsl-memory.json"
        events.append("memory")
        return {"configured_ceiling_bytes": 32 * 1024**3, "activation": "next_vm_start"}

    monkeypatch.setattr(wsl_memory, "prepare_windows_wsl_memory", memory)
    with pytest.raises(StopBeforeBoot):
        core.prepare_windows_core_runtime(SimpleNamespace(), "unused-before-boot")
    assert events == (["memory", "setup"] if opt_in else ["setup"])
