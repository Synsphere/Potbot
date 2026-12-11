from __future__ import annotations

import codecs
from pathlib import Path
from types import SimpleNamespace

import pytest

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.syn_release.wsl_memory import configured_memory, prepare_windows_wsl_memory


def test_default_ceiling_uses_physical_memory_and_is_idempotent():
    updated, ceiling, added = configured_memory(None, 32 * 1024**3)
    assert added and ceiling == 32 * 1024**3
    assert updated == b"[wsl2]\r\nmemory=32768MB\r\n"
    assert configured_memory(updated, 32 * 1024**3) == (updated, ceiling, False)


def test_preserves_kernel_network_swap_comments_bom_and_crlf():
    original = codecs.BOM_UTF8 + (
        b"# operator settings\r\n[wsl2]\r\nkernel=C:\\\\custom\\\\bzImage\r\n"
        b"dnsProxy=false\r\nswap=4GB\r\n[experimental]\r\nautoMemoryReclaim=gradual\r\n"
    )
    updated, ceiling, added = configured_memory(original, 34187624448)
    assert added and ceiling <= 34187624448
    assert updated.replace(b"memory=32603MB\r\n", b"") == original


def test_preserves_explicit_user_memory_limit():
    raw = b"[wsl2]\nmEmOrY = 12GB # another workload\nprocessors=4\n"
    assert configured_memory(raw, 32 * 1024**3) == (raw, 12 * 1024**3, False)


@pytest.mark.parametrize(
    "raw", [b"[wsl2]\nmemory=4GB\nMemory=8GB\n", b"[wsl2]\n[wsl2]\n", b"[wsl2\n"]
)
def test_ambiguous_configuration_is_rejected(raw):
    with pytest.raises(StateMismatchError):
        configured_memory(raw, 32 * 1024**3)


@pytest.mark.parametrize(
    "raw",
    [
        b"[wsl2]\nmemory=unlimited\n",
        b"[wsl2]\nmemory=-1GB\n",
        b"[wsl2]\rsecret=x",
        b"\xff\xfe\x00\x00",
    ],
)
def test_invalid_configuration_is_rejected(raw):
    with pytest.raises(InvalidInputError):
        configured_memory(raw, 32 * 1024**3)


def test_running_unrelated_distribution_is_retained(tmp_path: Path, monkeypatch):
    from potbot.syn_release import host

    calls = []
    monkeypatch.setattr(host, "run_host", lambda args: calls.append(args) or "Ubuntu\n")
    manager = SimpleNamespace(root=tmp_path / "manager", wsl="wsl.exe")
    config = tmp_path / ".wslconfig"
    receipt = tmp_path / "evidence" / "memory.json"
    result = prepare_windows_wsl_memory(
        manager, config=config, receipt=receipt, physical_bytes=32 * 1024**3
    )
    assert result["activation"] == "restart_pending"
    assert result["default_added"] and not result["runtime_memory_verified"]
    assert not result["shutdown_dispatched"]
    assert calls == [["wsl.exe", "--list", "--running", "--quiet"]]
    assert receipt.is_file() and config.read_bytes() == b"[wsl2]\r\nmemory=32768MB\r\n"


def test_kernel_rollback_transaction_keeps_exact_configuration(tmp_path: Path, monkeypatch):
    from potbot.syn_release import host

    monkeypatch.setattr(host, "run_host", lambda args: "")
    manager = SimpleNamespace(root=tmp_path / "manager", wsl="wsl.exe")
    transaction = manager.root / "wsl-kernel/change.json"
    transaction.parent.mkdir(parents=True)
    transaction.write_text("retained")
    config = tmp_path / ".wslconfig"
    original = b"[wsl2]\nkernel=managed\n"
    config.write_bytes(original)
    result = prepare_windows_wsl_memory(manager, config=config, physical_bytes=32 * 1024**3)
    assert result["activation"] == "kernel_transaction_pending"
    assert result["configured_ceiling_bytes"] is None
    assert not result["default_added"] and config.read_bytes() == original
