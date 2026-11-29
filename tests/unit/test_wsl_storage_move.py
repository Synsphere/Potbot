"""Filesystem/registry fixtures only; no Syn identity or real distro is created."""

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

import potbot.syn_release.host as host
from potbot.domain.errors import CapabilityUnavailableError, StateMismatchError


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def move_env(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "is_windows", lambda: True)
    monkeypatch.setenv("SystemRoot", str(tmp_path / "windows"))
    root = tmp_path / "owner"
    root.mkdir()
    manager = host.WslOperatorHost(root)
    manager.location.mkdir()
    payload = b"filesystem fixture; not a VHD or native identity"
    (manager.location / "ext4.vhdx").write_bytes(payload)
    vault = root / "custody-marker"
    vault.write_bytes(b"retained fixture marker; no key material")
    record = {
        "profile": "potbot.syn-wsl-host/1",
        "installation_id": "fixture-installation",
        "distro": host.DISTRO,
        "distribution": host.UBUNTU,
        "user": host.OPERATOR_USER,
        "state": "ready",
        "location": str(manager.location),
        "registration_id": "a" * 32,
        "prerequisite_revision": host.PREREQUISITE_REVISION,
        "controller": {"fixture_marker": "retain without replacing"},
    }
    manager._write_receipt(record)
    state = {"registration": host.WslRegistration("a" * 32, manager.location, 2)}
    monkeypatch.setattr(host, "_registered_distro", lambda: state["registration"])
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        assert argv[1:] == ["--list", "--running", "--quiet"]
        return ""

    monkeypatch.setattr(host, "run_host", run)
    return SimpleNamespace(
        manager=manager,
        root=root,
        record=record,
        state=state,
        payload=payload,
        target=tmp_path / "relocated",
        original_sha=digest(manager.receipt),
        vault=vault,
        vault_sha=digest(vault),
        calls=calls,
    )


def begin(env):
    return env.manager.prepare_storage_move(env.target, expected_receipt_sha256=env.original_sha)


def fixture_move(env):
    begin(env)
    env.manager.location.rename(env.target)
    env.state["registration"] = host.WslRegistration("a" * 32, env.target, 2)


def finish(env, **kwargs):
    return env.manager.retain_storage_move(
        expected_receipt_sha256=env.original_sha,
        vhdx_sha256=hashlib.sha256(env.payload).hexdigest(),
        vhdx_bytes=len(env.payload),
        **kwargs,
    )


def test_prepare_fences_setup_and_dispatch_without_moving_or_touching_custody(move_env):
    env = move_env
    source = env.manager.location
    move = begin(env)
    assert move["source"] == str(source)
    assert move["destination"] == str(env.target)
    assert source.is_dir() and not env.target.exists()
    assert digest(env.vault) == env.vault_sha
    assert env.manager._read_receipt()["state"] == "installing"
    with pytest.raises(CapabilityUnavailableError, match="storage migration"):
        env.manager.setup()
    with pytest.raises(StateMismatchError, match="not ready"):
        env.manager.command("/usr/bin/true", [])
    assert env.calls == []


def test_changed_owner_receipt_is_not_fenced(move_env):
    env = move_env
    before = env.manager.receipt.read_bytes()
    with pytest.raises(StateMismatchError, match="ownership changed"):
        env.manager.prepare_storage_move(env.target, expected_receipt_sha256="f" * 64)
    assert env.manager.receipt.read_bytes() == before


@pytest.mark.parametrize("kind", ["existing", "inside-custody", "inside-source", "relative"])
def test_invalid_destination_never_changes_owner_receipt(move_env, kind):
    env = move_env
    destination = env.target
    if kind == "existing":
        destination.mkdir()
    elif kind == "inside-custody":
        destination = env.root / "other"
    elif kind == "inside-source":
        destination = env.manager.location / "nested"
    else:
        destination = Path("relative")
    before = env.manager.receipt.read_bytes()
    with pytest.raises(StateMismatchError):
        env.manager.prepare_storage_move(destination, expected_receipt_sha256=env.original_sha)
    assert env.manager.receipt.read_bytes() == before


def test_same_pending_prepare_is_idempotent_but_another_destination_is_refused(move_env):
    env = move_env
    expected = begin(env)
    before = env.manager.receipt.read_bytes()
    assert begin(env) == expected
    with pytest.raises(StateMismatchError, match="different storage migration"):
        env.manager.prepare_storage_move(
            env.target.with_name("other"), expected_receipt_sha256=env.original_sha
        )
    assert env.manager.receipt.read_bytes() == before


def test_verified_fixture_move_retains_registration_controller_and_custody_root(move_env):
    env = move_env
    fixture_move(env)
    ready = finish(env)
    assert ready["state"] == "ready" and ready["location"] == str(env.target)
    assert ready["controller"] == env.record["controller"]
    assert ready["installation_id"] == env.record["installation_id"]
    assert ready["registration_id"] == env.record["registration_id"]
    assert "storage_move" not in ready and "setup_phase" not in ready
    assert ready["storage"]["source_receipt_sha256"] == env.original_sha
    assert digest(env.vault) == env.vault_sha
    fresh = host.WslOperatorHost(env.root)
    assert fresh.root == env.root and fresh.location == env.target
    assert fresh.command("/usr/bin/true", [])[-1] == "/usr/bin/true"
    assert len(env.calls) == 2


@pytest.mark.parametrize("failure", ["missing", "identity", "location", "version", "state"])
def test_changed_registration_cannot_be_adopted(move_env, failure):
    env = move_env
    fixture_move(env)
    registration = env.state["registration"]
    if failure == "missing":
        registration = None
    else:
        registration = host.WslRegistration(
            "b" * 32 if failure == "identity" else "a" * 32,
            env.root if failure == "location" else env.target,
            1 if failure == "version" else 2,
            0 if failure == "state" else 1,
        )
    env.state["registration"] = registration
    before = env.manager.receipt.read_bytes()
    with pytest.raises(StateMismatchError, match="registration differs"):
        finish(env)
    assert env.manager.receipt.read_bytes() == before
    assert digest(env.vault) == env.vault_sha


def test_corrupt_copy_stays_fenced(move_env):
    env = move_env
    fixture_move(env)
    (env.target / "ext4.vhdx").write_bytes(b"x" * len(env.payload))
    before = env.manager.receipt.read_bytes()
    with pytest.raises(StateMismatchError, match="complete verification"):
        finish(env)
    assert env.manager.receipt.read_bytes() == before


def test_disk_modified_during_hash_stays_fenced(move_env, monkeypatch):
    env = move_env
    fixture_move(env)
    original = hashlib.file_digest

    def mutate(reader, algorithm):
        result = original(reader, algorithm)
        with (env.target / "ext4.vhdx").open("ab") as output:
            output.write(b"changed")
        return result

    monkeypatch.setattr(host.hashlib, "file_digest", mutate)
    with pytest.raises(StateMismatchError, match="changed or failed"):
        finish(env)
    assert env.manager._read_receipt()["state"] == "installing"


@pytest.mark.parametrize("when", ["before", "during"])
def test_running_distribution_is_refused_before_committing(move_env, monkeypatch, when):
    env = move_env
    fixture_move(env)
    calls = []

    def running(argv, **kwargs):
        calls.append(argv)
        return host.DISTRO if when == "before" or len(calls) == 2 else ""

    monkeypatch.setattr(host, "run_host", running)
    before = env.manager.receipt.read_bytes()
    with pytest.raises(StateMismatchError, match="Stop the owned distro"):
        finish(env)
    assert env.manager.receipt.read_bytes() == before


def test_cancel_restores_original_metadata_only_before_physical_move(move_env):
    env = move_env
    begin(env)
    assert env.manager.cancel_storage_move(expected_receipt_sha256=env.original_sha) == env.record
    assert digest(env.manager.receipt) == env.original_sha
    assert digest(env.vault) == env.vault_sha


def test_cancel_after_physical_move_cannot_claim_original_storage(move_env):
    env = move_env
    fixture_move(env)
    before = env.manager.receipt.read_bytes()
    with pytest.raises(StateMismatchError, match="differs"):
        env.manager.cancel_storage_move(expected_receipt_sha256=env.original_sha)
    assert env.manager.receipt.read_bytes() == before


@pytest.mark.parametrize("tamper", ["unbound-location", "registration", "hash", "extra-field"])
def test_stored_selection_tampering_preserves_fail_closed_location_checks(move_env, tamper):
    env = move_env
    fixture_move(env)
    ready = finish(env)
    if tamper == "unbound-location":
        ready.pop("storage")
    elif tamper == "registration":
        ready["storage"]["registration_id"] = "b" * 32
    elif tamper == "hash":
        ready["storage"]["vhdx_sha256"] = "not-a-digest"
    else:
        ready["storage"]["unreviewed"] = True
    env.manager._write_receipt(ready)
    with pytest.raises(StateMismatchError):
        host.WslOperatorHost(env.root)._read_receipt()


def test_default_location_and_unmoved_receipt_remain_compatible(move_env):
    env = move_env
    fresh = host.WslOperatorHost(env.root)
    assert fresh.location == env.root / "distro"
    assert fresh._read_receipt() == env.record
    assert "storage" not in env.record


def test_cached_owner_rechecks_the_stored_selection_before_dispatch(move_env):
    env = move_env
    fixture_move(env)
    ready = finish(env)
    ready["storage"]["vhdx_sha256"] = "invalid"
    env.manager._write_receipt(ready)
    with pytest.raises(StateMismatchError, match="storage selection"):
        env.manager.command("/usr/bin/true", [])


def test_pre_move_owner_instance_cannot_dispatch_after_location_changes(move_env):
    env = move_env
    stale = host.WslOperatorHost(env.root)
    fixture_move(env)
    finish(env)
    with pytest.raises(StateMismatchError, match="ownership receipt"):
        stale.command("/usr/bin/true", [])
