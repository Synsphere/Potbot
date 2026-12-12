"""Base-OS execution in owned systemd cgroups under the workspace account.

The privileged controller admits only installed recipes and current direct
grants. It never accepts argv, an OS account, environment variables or a path
from an incoming work value. No sandbox/namespace profile is applied here.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID

from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.domain.remote_execution import envelope
from potbot.domain.serialization import canonical_json
from potbot.tools.controlled_remote import ControlledRemote
from potbot.tools.native_units import empty_cgroup
from potbot.tools.remote_effect_journal import EffectJournal

MAX_OUTPUT = 65536


@dataclass(frozen=True)
class NativeOperation:
    operation_id: str
    installation_sha256: str
    environment_sha256: str
    permission: str
    argv: tuple[str, ...]
    executable_sha256: str
    max_wall_seconds: int
    memory_bytes: int
    cpu_percent: int

    def __post_init__(self) -> None:
        from potbot.domain.live_controls import digest

        for value in (
            self.operation_id,
            self.installation_sha256,
            self.environment_sha256,
            self.executable_sha256,
        ):
            digest(value)
        if (
            self.permission not in {"tool.execute", "model.invoke", "apps.launch"}
            or not isinstance(self.argv, tuple)
            or not 1 <= len(self.argv) <= 32
            or any(
                not isinstance(item, str)
                or not item
                or len(item) > 4096
                or any(ord(char) < 32 for char in item)
                for item in self.argv
            )
            or not (Path(self.argv[0]).is_absolute() or PurePosixPath(self.argv[0]).is_absolute())
            or type(self.max_wall_seconds) is not int
            or not 1 <= self.max_wall_seconds <= 300
            or type(self.memory_bytes) is not int
            or not 16 * 1024**2 <= self.memory_bytes <= 64 * 1024**3
            or type(self.cpu_percent) is not int
            or not 1 <= self.cpu_percent <= 800
        ):
            raise ScopeDeniedError("Native work requires a bounded controller-installed operation")


def checked_executable(operation: NativeOperation) -> None:
    path = Path(operation.argv[0])
    if path.resolve(strict=True) != path:
        raise ScopeDeniedError("The installed native entrypoint is redirected")
    for parent in path.parents:
        info = parent.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ScopeDeniedError("The native entrypoint has a writable parent")
    before = path.lstat()
    if (
        not stat.S_ISREG(before.st_mode)
        or before.st_uid != 0
        or before.st_mode & 0o022
        or not before.st_mode & 0o111
        or before.st_nlink != 1
        or before.st_size > 128 * 1024**2
    ):
        raise ScopeDeniedError("The installed native entrypoint is not protected")
    with path.open("rb") as reader:
        actual = hashlib.file_digest(reader, "sha256").hexdigest()
    after = path.lstat()
    if (
        any(
            getattr(before, name) != getattr(after, name)
            for name in (
                "st_dev",
                "st_ino",
                "st_mode",
                "st_uid",
                "st_gid",
                "st_nlink",
                "st_size",
                "st_mtime_ns",
                "st_ctime_ns",
            )
        )
        or actual != operation.executable_sha256
    ):
        raise ScopeDeniedError("Native executable bytes differ from the installed recipe")


class SystemdNativeExecutor:
    def __init__(
        self,
        journal: EffectJournal,
        *,
        control: ControlledRemote,
        workspace_id: UUID,
        project_root: Path,
        account: str,
        uid: int,
        gid: int,
        operations: tuple[NativeOperation, ...],
        memory_capacity_bytes: int,
        max_concurrent: int,
    ) -> None:
        import sys

        if sys.platform != "linux" or os.getuid() != 0:
            raise ScopeDeniedError(
                "Native execution requires the privileged Linux workspace controller"
            )
        import pwd

        if (
            type(control) is not ControlledRemote
            or control.workspace != str(workspace_id)
            or control.project != project_root
            or any(op.environment_sha256 != control.environment for op in operations)
        ):
            raise ScopeDeniedError("Native execution requires the provisioned remote workspace")
        control.require()
        self.control = control

        total_memory = (
            int(
                next(
                    row.split()[1]
                    for row in Path("/proc/meminfo").read_text().splitlines()
                    if row.startswith("MemTotal:")
                )
            )
            * 1024
        )
        if (
            type(memory_capacity_bytes) is not int
            or not 16 * 1024**2 <= memory_capacity_bytes <= total_memory
            or type(max_concurrent) is not int
            or not 1 <= max_concurrent <= 32
        ):
            raise ScopeDeniedError("Native node resource allowance differs from the measured host")
        self.memory_capacity_bytes, self.max_concurrent = memory_capacity_bytes, max_concurrent

        user = pwd.getpwnam(account)
        if (
            account != "potbot-w-" + workspace_id.hex[:16]
            or (user.pw_uid, user.pw_gid) != (uid, gid)
            or uid == 0
            or project_root.resolve(strict=True) != project_root
            or project_root.is_symlink()
            or project_root.stat().st_uid != uid
            or user.pw_dir != str(project_root)
            or journal.directory.is_relative_to(project_root)
        ):
            raise ScopeDeniedError(
                "Native execution resources differ from the registered workspace account"
            )
        self.journal, self.workspace_id, self.project_root = journal, workspace_id, project_root
        self.uid, self.gid = uid, gid
        self.operations = {item.operation_id: item for item in operations}
        if len(self.operations) != len(operations):
            raise ScopeDeniedError("Native execution requires distinct installed operations")
        self.boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()

    def command(self, argv: list[str]) -> bytes:
        # Retirement and observation must remain possible after revocation.
        if argv and argv[0] == "/usr/bin/systemd-run":
            self.control.require()
            if (
                argv[:3] != ["/usr/bin/systemd-run", "--quiet", "--no-block"]
                or len(argv) < 9
                or not re.fullmatch(r"--unit=potbot-r[wa]-[0-9a-f]{32}\.service", argv[3])
                or argv[4:7]
                != [
                    "--uid=" + str(self.uid),
                    "--gid=" + str(self.gid),
                    "--working-directory=" + str(self.project_root),
                ]
                or "--" not in argv
                or not any(
                    tuple(argv[argv.index("--") + 1 :]) == op.argv
                    for op in self.operations.values()
                )
            ):
                raise ScopeDeniedError("Native launch is outside the registered workspace recipe")
        elif (
            len(argv) not in (3, 4)
            or argv[0] != "/usr/bin/systemctl"
            or not re.fullmatch(r"potbot-r[wa]-[0-9a-f]{32}\.service", argv[2])
            or (
                argv[1:] != ["stop", argv[2]]
                and argv[1:]
                != [
                    "show",
                    argv[2],
                    "--property=LoadState,ActiveState,SubState,MainPID,ExecMainCode,ExecMainStatus,ControlGroup",
                ]
            )
        ):
            raise ScopeDeniedError("Only owned workspace service operations are permitted")
        try:
            result = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise StateMismatchError(
                "Native service manager did not confirm the operation"
            ) from None
        if result.returncode or len(result.stdout) > 16384:
            raise StateMismatchError("Native service manager refused or exceeded its output bound")
        return result.stdout

    def _operation(self, selected: dict[str, Any]) -> NativeOperation:
        self.control.require(selected)
        operation = self.operations.get(selected["operationId"])
        if (
            operation is None
            or selected["targetWorkspaceId"] != str(self.workspace_id)
            or operation.permission == "apps.launch"
            or operation.permission != selected["permission"]
            or operation.installation_sha256 != selected["installationSha256"]
            or operation.environment_sha256 != selected["environmentSha256"]
        ):
            raise ScopeDeniedError("Remote work differs from the exact installed native operation")
        checked_executable(operation)
        return operation

    def admit(self, value: Any) -> dict[str, Any]:
        # Caller has already verified the authenticated native source, current
        # target grant, task and budget. This method adds local resource checks.
        selected = envelope(value)
        operation = self._operation(selected)
        retained, created = self.journal.intent(
            selected,
            boot_id=self.boot_id,
            memory_bytes=operation.memory_bytes,
            capacity_bytes=self.memory_capacity_bytes,
            max_active=self.max_concurrent,
        )
        if not created:
            return self.reconcile(selected["effectId"])
        directory = self.journal.directory / UUID(selected["effectId"]).hex
        directory.mkdir(mode=0o700)
        input_path, output_path = directory / "input.json", directory / "output.json"
        for path, raw in (
            (input_path, canonical_json(selected["input"]).encode()),
            (output_path, b""),
        ):
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        try:
            # Native cgroups supply ownership/accounting/cancellation. None of
            # these properties requests namespaces or systemd sandboxing.
            self.command(
                [
                    "/usr/bin/systemd-run",
                    "--quiet",
                    "--no-block",
                    "--unit=" + retained["unit"],
                    "--uid=" + str(self.uid),
                    "--gid=" + str(self.gid),
                    "--working-directory=" + str(self.project_root),
                    "--property=Type=exec",
                    "--property=RemainAfterExit=yes",
                    "--property=KillMode=control-group",
                    "--property=Slice=system.slice",
                    "--property=TimeoutStopSec=3",
                    "--property=SendSIGKILL=yes",
                    "--property=RuntimeMaxSec=" + str(operation.max_wall_seconds),
                    "--property=MemoryMax=" + str(operation.memory_bytes),
                    "--property=CPUQuota=" + str(operation.cpu_percent) + "%",
                    "--property=TasksMax=32",
                    "--property=LimitNOFILE=256",
                    "--property=LimitFSIZE=" + str(MAX_OUTPUT),
                    "--property=StandardInput=file:" + str(input_path),
                    "--property=StandardOutput=file:" + str(output_path),
                    "--property=StandardError=null",
                    "--setenv=HOME=" + str(self.project_root),
                    "--setenv=XDG_CACHE_HOME=" + str(self.project_root / "models/cache"),
                    "--setenv=HF_HOME=" + str(self.project_root / "models/huggingface"),
                    "--setenv=PATH=/usr/bin:/bin",
                    "--setenv=LANG=C.UTF-8",
                    "--",
                    *operation.argv,
                ]
            )
            return self.journal.transition(
                selected["effectId"], expected_sequence=retained["sequence"], state="running"
            )
        except Exception:
            # Intent was durably written before any launch. Even a lost start
            # acknowledgement cannot authorize a second systemd unit/effect.
            return self.journal.transition(
                selected["effectId"],
                expected_sequence=retained["sequence"],
                state="outcome_unknown",
            )

    def _unit(self, unit: str) -> dict[str, str]:
        if re.fullmatch(r"potbot-r[wa]-[0-9a-f]{32}\.service", unit) is None:
            raise ScopeDeniedError("Native work does not name a controller-owned unit")
        raw = self.command(
            [
                "/usr/bin/systemctl",
                "show",
                unit,
                "--property=LoadState,ActiveState,SubState,MainPID,ExecMainCode,ExecMainStatus,ControlGroup",
            ]
        )
        return dict(line.split("=", 1) for line in raw.decode("utf-8").splitlines())

    def reconcile(self, effect_id: str) -> dict[str, Any]:
        current = self.journal.read(effect_id)
        if current["unit"] != "potbot-rw-" + UUID(effect_id).hex + ".service":
            raise ScopeDeniedError("Native effect unit differs from its original identifier")
        if current["state"] in {"succeeded", "failed", "cancelled"}:
            return current
        if current["bootId"] != self.boot_id:
            self.journal.release_resources(effect_id)
            if current["state"] == "outcome_unknown":
                return current
            return self.journal.transition(
                effect_id,
                expected_sequence=current["sequence"],
                state="outcome_unknown",
                outcome={"reason": "target_restarted_no_relaunch"},
            )
        try:
            unit = self._unit(current["unit"])
        except StateMismatchError:
            return current
        if unit.get("LoadState") != "loaded":
            self.journal.release_resources(effect_id)
            if current["state"] != "outcome_unknown":
                return self.journal.transition(
                    effect_id,
                    expected_sequence=current["sequence"],
                    state="outcome_unknown",
                    outcome={"reason": "unit_absent_no_relaunch"},
                )
            return current
        if unit.get("SubState") not in {"exited", "dead", "failed"}:
            return current
        if unit.get("MainPID") != "0":
            raise StateMismatchError(
                "Native effect claims completion while its main process remains"
            )
        self.command(["/usr/bin/systemctl", "stop", current["unit"]])
        retired = self._unit(current["unit"])
        if retired.get("MainPID") != "0" or retired.get("ActiveState") not in {
            "inactive",
            "failed",
        }:
            raise StateMismatchError("Native effect descendants have not retired")
        self._empty_cgroup(unit, current["unit"])
        self.journal.release_resources(effect_id)
        output = self.journal.directory / UUID(effect_id).hex / "output.json"
        before = output.lstat()
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != 0
            or before.st_nlink != 1
            or before.st_size > MAX_OUTPUT
        ):
            raise StateMismatchError("Native output is unbounded or redirected")
        raw = output.read_bytes()
        after = output.lstat()
        if any(
            getattr(before, name) != getattr(after, name)
            for name in (
                "st_dev",
                "st_ino",
                "st_mode",
                "st_uid",
                "st_gid",
                "st_nlink",
                "st_size",
                "st_mtime_ns",
                "st_ctime_ns",
            )
        ):
            raise StateMismatchError("Native output changed during reconciliation")
        succeeded = unit.get("ExecMainCode") == "1" and unit.get("ExecMainStatus") == "0"
        return self.journal.transition(
            effect_id,
            expected_sequence=current["sequence"],
            state="succeeded" if succeeded else "failed",
            outcome={
                "returnCode": int(unit["ExecMainStatus"]),
                "outputSha256": hashlib.sha256(raw).hexdigest(),
                "outputBytes": len(raw),
            },
        )

    def cancel(self, effect_id: str, *, reason: str) -> dict[str, Any]:
        current = self.journal.read(effect_id)
        if current["unit"] != "potbot-rw-" + UUID(effect_id).hex + ".service":
            raise ScopeDeniedError("Native effect unit differs from its original identifier")
        if current["state"] in {"succeeded", "failed", "cancelled"}:
            return current
        if current["bootId"] != self.boot_id:
            return self.reconcile(effect_id)
        original_unit = self._unit(current["unit"])
        if original_unit.get("LoadState") != "loaded":
            return self.reconcile(effect_id)
        self.command(["/usr/bin/systemctl", "stop", current["unit"]])
        unit = self._unit(current["unit"])
        if unit.get("MainPID") != "0" or unit.get("ActiveState") not in {"inactive", "failed"}:
            raise StateMismatchError("Native cancellation has not confirmed process retirement")
        self._empty_cgroup(original_unit, current["unit"])
        self.journal.release_resources(effect_id)
        return self.journal.transition(
            effect_id,
            expected_sequence=current["sequence"],
            state="cancelled",
            outcome={"reason": reason},
        )

    @staticmethod
    def _empty_cgroup(unit: dict[str, str], unit_name: str) -> None:
        empty_cgroup(unit, unit_name, kind="effect")

    def tick(self, *, authority_valid: Any) -> None:
        # The receiver invokes this independently of new incoming requests.
        # Revocation, transport loss or expiry retires the complete unit cgroup.
        now = datetime.now(UTC)
        for effect in self.journal.active():
            if effect["bootId"] != self.boot_id:
                self.reconcile(effect["effectId"])
            elif datetime.fromisoformat(effect["leaseExpiresAt"]) <= now or not authority_valid(
                effect["effectId"]
            ):
                self.cancel(effect["effectId"], reason="control_lease_expired_or_revoked")
            else:
                self.reconcile(effect["effectId"])
