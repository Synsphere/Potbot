import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools import scoped_launcher
from potbot.tools import scoped_provision as provision


def test_wsl_prefixed_cgroup_membership_resolves_the_delegated_keeper() -> None:
    raw = "0::/wsl-user/distro-280/system.slice/potbot-scoped-worker-cgroups.service/keeper\n"
    assert provision._delegated_cgroup_from_membership(raw) == Path(
        "/sys/fs/cgroup/wsl-user/distro-280/system.slice/potbot-scoped-worker-cgroups.service"
    )


def test_runtime_units_use_discovered_cgroup_and_distinct_auditor_gid() -> None:
    cgroup = Path("/sys/fs/cgroup/wsl-user/distro-7/system.slice") / provision.KEEPER
    files = provision._runtime_units(
        Path("/root/venv/bin/python"),
        Path("/usr/local/libexec/potbot-cgroup-join"),
        Path("/usr/bin/strace"),
        "a" * 64,
        "b" * 64,
        1000,
        1000,
        998,
        997,
        cgroup,
    )
    broker = files[provision.UNIT_DIR / provision.BROKER]
    assert f"accept {cgroup}" in broker
    assert " 1000 1000 998 997\n" in broker
    assert f"POTBOT_OPERATOR_CGROUP_ROOT={cgroup}\n" in files[provision.ENV_FILE]
    credentials = scoped_launcher._credentials(
        998,
        997,
        "-all,+net_admin",
        supplementary_gids=(1000,),
    )
    assert "--reuid=998" in credentials and "--regid=997" in credentials
    assert "--groups=1000" in credentials
    assert "--clear-groups" not in credentials

    worker_credentials = scoped_launcher._credentials(1000, 1000)
    assert "--clear-groups" in worker_credentials
    assert not any(item.startswith("--groups=") for item in worker_credentials)


def test_existing_private_audit_directory_migrates_only_its_group(tmp_path, monkeypatch) -> None:
    audit = tmp_path / "audit"
    audit.mkdir(mode=0o700)
    audit.chmod(0o700)
    actual = audit.lstat()
    uid = actual.st_uid
    old_gid, new_gid = 1000, 69
    migrated = False
    real_lstat = Path.lstat

    def lstat(path: Path):
        info = real_lstat(path)
        if path != audit:
            return info
        return SimpleNamespace(
            st_mode=info.st_mode,
            st_uid=uid,
            st_gid=new_gid if migrated else old_gid,
        )

    def chown(path: Path, owner: int, group: int) -> None:
        nonlocal migrated
        assert path == audit
        assert owner == -1
        assert group == new_gid
        migrated = True

    monkeypatch.setattr(provision, "AUDIT", audit)
    monkeypatch.setattr(Path, "lstat", lstat)
    monkeypatch.setattr(provision.os, "chown", chown)

    assert provision._audit_directory(uid, new_gid) is False
    assert migrated is True


def test_existing_audit_directory_with_wrong_owner_or_mode_is_still_refused(
    tmp_path, monkeypatch
) -> None:
    audit = tmp_path / "audit"
    audit.mkdir(mode=0o755)
    audit.chmod(0o755)
    monkeypatch.setattr(provision, "AUDIT", audit)
    with pytest.raises(CapabilityUnavailableError, match="different owner or mode"):
        provision._audit_directory(audit.stat().st_uid, audit.stat().st_gid)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux systemd provisioning")
def test_failed_socket_start_rolls_back_fresh_keeper_and_launcher_files(tmp_path, monkeypatch):
    units = tmp_path / "units"
    units.mkdir()
    env = tmp_path / "configuration" / "monitor.env"
    env.parent.mkdir()
    audit = tmp_path / "state" / "audit"
    cgroup = tmp_path / "cgroup"
    cgroup.mkdir()
    monkeypatch.setattr(provision, "UNIT_DIR", units)
    monkeypatch.setattr(provision, "ENV_FILE", env)
    monkeypatch.setattr(provision, "AUDIT", audit)
    monkeypatch.setattr(provision, "DEFAULT_SOCKET", tmp_path / "launcher.sock")
    monkeypatch.setattr(provision, "_protected", lambda path: None)
    monkeypatch.setattr(provision, "_keeper_cgroup", lambda: cgroup)
    monkeypatch.setattr(
        provision,
        "_keeper_unit",
        lambda python, uid, gid: {units / provision.KEEPER: "keeper"},
    )
    monkeypatch.setattr(
        provision,
        "_runtime_units",
        lambda *args: {
            units / provision.SOCKET: "generated",
            env: "retained",
        },
    )

    def inspect(path, content):
        return "current" if path.exists() and path.read_text() == content else "missing"

    def audit_directory(uid, gid):
        audit.mkdir()
        return True

    operations = []

    def systemctl(*args, check=True):
        operations.append(args)
        if args[0] == "is-active":
            return subprocess.CompletedProcess(args, 1, "", "")
        if args[0] == "is-enabled":
            return subprocess.CompletedProcess(args, 4, "not-found\n", "")
        if args[:2] == ("start", provision.SOCKET):
            assert (units / provision.KEEPER).is_file()
            assert (units / provision.SOCKET).is_file()
            raise CapabilityUnavailableError("cannot start")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(provision, "_inspect", inspect)
    monkeypatch.setattr(provision, "_audit_directory", audit_directory)
    monkeypatch.setattr(provision, "_manager", systemctl)
    env.write_text("retained")

    with pytest.raises(CapabilityUnavailableError, match="cannot start"):
        provision._apply(
            Path("/root/venv/bin/python"),
            Path("/usr/local/libexec/potbot-cgroup-join"),
            Path("/usr/bin/strace"),
            "a" * 64,
            "b" * 64,
            1000,
            1000,
            998,
            997,
        )

    assert env.read_text() == "retained"
    assert not (units / provision.KEEPER).exists()
    assert not (units / provision.SOCKET).exists()
    assert not audit.parent.exists()
    assert operations[-4:] == [
        ("stop", provision.SOCKET),
        ("disable", provision.SOCKET),
        ("stop", provision.KEEPER),
        ("daemon-reload",),
    ]


def test_legacy_potbot_keeper_is_upgradeable_but_foreign_unit_is_refused(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(provision, "UNIT_DIR", tmp_path)
    monkeypatch.setattr(provision, "_protected", lambda path: None)
    keeper = tmp_path / provision.KEEPER
    desired = provision._keeper_unit(Path("/root/venv/bin/python"), 1000, 1000)[keeper]
    legacy = desired.removeprefix(provision._MANAGED_HEADER)
    keeper.write_text(legacy, encoding="ascii")
    keeper.chmod(0o644)

    assert provision._inspect(keeper, desired) == "stale"

    keeper.write_text(
        legacy.replace(
            "Description=Potbot scoped worker accounting subtree",
            "Description=administrator-owned replacement",
        ),
        encoding="ascii",
    )
    with pytest.raises(CapabilityUnavailableError, match="existing configuration was kept"):
        provision._inspect(keeper, desired)


def test_stale_managed_file_is_atomically_replaced_and_restorable(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(provision, "UNIT_DIR", tmp_path)
    monkeypatch.setattr(provision, "_protected", lambda path: None)
    keeper = tmp_path / provision.KEEPER
    desired = provision._keeper_unit(Path("/root/venv/bin/python"), 1000, 1000)[keeper]
    legacy = desired.removeprefix(provision._MANAGED_HEADER)
    keeper.write_text(legacy, encoding="ascii")
    keeper.chmod(0o644)

    state = provision._inspect(keeper, desired)
    previous = provision._publish(keeper, desired, state)
    assert previous == legacy.encode("ascii")
    assert keeper.read_text(encoding="ascii") == desired

    provision._restore(keeper, previous)
    assert keeper.read_text(encoding="ascii") == legacy


def test_wsl_scope_detaches_only_known_infrastructure_9p_mounts(tmp_path, monkeypatch) -> None:
    mountinfo = tmp_path / "mountinfo"
    rows = [
        "1 0 0:1 / /usr/lib/wsl/drivers ro - 9p drivers ro",
        "2 0 0:2 / /usr/lib/wsl/lib ro - 9p lib ro",
        "3 0 0:3 / /init ro - 9p tools ro",
        "4 0 0:4 / /mnt/wslg ro - 9p wslg ro",
        "5 4 0:5 / /mnt/wslg/distro ro - 9p distro ro",
        "6 4 0:6 / /mnt/wslg/doc ro - 9p doc ro",
        "7 4 0:7 / /mnt/wslg/versions.txt ro - 9p versions ro",
    ]
    mountinfo.write_text("\n".join(rows) + "\n", encoding="utf-8")
    removed = []

    def run(argv, **kwargs):
        removed.append(argv[-1])
        target = argv[-1]
        mountinfo.write_text(
            "\n".join(row for row in mountinfo.read_text().splitlines() if row.split()[4] != target)
            + "\n",
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(scoped_launcher.subprocess, "run", run)
    scoped_launcher._detach_wsl_infrastructure_shares(mountinfo)
    expected = {row.split()[4] for row in rows}
    assert set(removed) == expected
    assert len(removed) == len(expected)
    # Mount depth governs safe detachment; unrelated peers need no fixed order.
    for mountpoint in expected:
        for child in expected:
            if child.startswith(mountpoint + "/"):
                assert removed.index(child) < removed.index(mountpoint)


def test_wsl_scope_rejects_arbitrary_remaining_drvfs_mount(tmp_path, monkeypatch) -> None:
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(
        "1 0 0:1 /C:/ /mnt/c rw - 9p drvfs rw\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        scoped_launcher.subprocess,
        "run",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not unmount /mnt/c")),
    )
    with pytest.raises(CapabilityUnavailableError, match="Windows filesystems"):
        scoped_launcher._detach_wsl_infrastructure_shares(mountinfo)


def test_wslg_prefix_accepts_future_nested_infrastructure_mounts() -> None:
    assert scoped_launcher._known_wsl_infrastructure_mount("/mnt/wslg")
    assert scoped_launcher._known_wsl_infrastructure_mount("/mnt/wslg/runtime/new-share")
    assert not scoped_launcher._known_wsl_infrastructure_mount("/mnt/wsl")
    assert not scoped_launcher._known_wsl_infrastructure_mount("/mnt/c")


def test_wsl_shared_nested_mounts_are_removed_from_scope_only(tmp_path, monkeypatch):
    parent = tmp_path / "parent-mountinfo"
    scope = tmp_path / "scope-mountinfo"
    raw = (
        "1 0 0:1 / /mnt/wsl/peer/workspace/models ro shared:7 - 9p fixture ro\n"
        "2 1 0:2 / /mnt/wsl/peer/workspace/models ro shared:8 - 9p fixture ro\n"
        "3 0 0:3 / /mnt/wsl/peer/workspace\\040models ro shared:9 - 9p fixture ro\n"
    )
    parent.write_text(raw)
    scope.write_text(raw)
    removed = []

    def umount(argv, **options):
        assert argv[:2] == ["/usr/bin/umount", "--"] and options["check"] is True
        target = argv[-1]
        removed.append(target)
        rows = scope.read_text().splitlines()
        encoded = target.replace(" ", r"\040")
        # Stacked mounts require one real detachment for each layer.
        index = next(index for index, row in enumerate(rows) if row.split()[4] == encoded)
        rows.pop(index)
        scope.write_text("\n".join(rows) + "\n")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(scoped_launcher.subprocess, "run", umount)
    scoped_launcher._detach_wsl_infrastructure_shares(scope)
    assert removed.count("/mnt/wsl/peer/workspace/models") == 2
    assert "/mnt/wsl/peer/workspace models" in removed
    assert parent.read_text() == raw
    assert scoped_launcher._windows_filesystem_mounts(scope.read_text()) == ()


def test_remaining_or_busy_windows_share_still_fences_the_worker(tmp_path, monkeypatch):
    scope = tmp_path / "mountinfo"
    scope.write_text("1 0 0:1 / /mnt/wsl/peer/workspace ro - 9p fixture ro\n")
    monkeypatch.setattr(
        scoped_launcher.subprocess,
        "run",
        lambda *args, **options: subprocess.CompletedProcess(args, 0),
    )
    with pytest.raises(CapabilityUnavailableError, match="Windows filesystems"):
        scoped_launcher._detach_wsl_infrastructure_shares(scope)
