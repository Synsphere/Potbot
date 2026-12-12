"""Native manual application sessions; detach never means process termination.

The Root runner validates the current direct grant before this supervisor is
called. Only its exact installed recipes run, under the registered workspace
account in a bounded, separately owned cgroup. Launch intent precedes PID 1.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.domain.remote_applications import launch
from potbot.tools.native_application_journal import ApplicationJournal
from potbot.tools.native_units import empty_cgroup
from potbot.tools.native_workspace_executor import SystemdNativeExecutor, checked_executable


class NativeApplications:
    def __init__(
        self, executor: SystemdNativeExecutor, display: Any, *, max_session_seconds: int
    ) -> None:
        if type(max_session_seconds) is not int or not 60 <= max_session_seconds <= 86400:
            raise ScopeDeniedError("Native application lifetime needs an installed bound")
        self.executor, self.display = executor, display
        self.maximum_seconds = max_session_seconds
        self.journal = ApplicationJournal(executor.journal)

    def start(self, value: Any) -> dict[str, Any]:
        selected = launch(value)
        self.executor.control.require(selected["lease"])
        operation = self.executor.operations.get(selected["operationId"])
        if (
            operation is None
            or operation.permission != "apps.launch"
            or operation.installation_sha256 != selected["installationSha256"]
            or operation.environment_sha256 != selected["environmentSha256"]
        ):
            raise ScopeDeniedError("Native application differs from its installed recipe")
        checked_executable(operation)
        # The separate display account owns Xpra. The workspace application
        # receives only its X11 display and a Root-owned read-only cookie copy.
        environment = self.display.application_environment(selected["guiEpoch"])
        if set(environment) != {"DISPLAY", "XAUTHORITY"}:
            raise ScopeDeniedError("The installed native display environment changed")
        retained, created = self.journal.intent(
            selected,
            boot_id=self.executor.boot_id,
            memory_bytes=operation.memory_bytes,
            capacity_bytes=self.executor.memory_capacity_bytes,
            max_active=self.executor.max_concurrent,
        )
        if not created:
            return self.status(selected["sessionId"])
        record = self.journal.record(selected["sessionId"])
        try:
            self.executor.command(
                [
                    "/usr/bin/systemd-run",
                    "--quiet",
                    "--no-block",
                    "--unit=" + record["unit"],
                    "--uid=" + str(self.executor.uid),
                    "--gid=" + str(self.executor.gid),
                    "--working-directory=" + str(self.executor.project_root),
                    "--property=Type=exec",
                    "--property=RemainAfterExit=yes",
                    "--property=KillMode=control-group",
                    "--property=Slice=system.slice",
                    "--property=BindsTo=" + self.display.unit_name,
                    "--property=After=" + self.display.unit_name,
                    "--property=TimeoutStopSec=3",
                    "--property=SendSIGKILL=yes",
                    "--property=TimeoutStartSec=" + str(operation.max_wall_seconds),
                    "--property=RuntimeMaxSec=" + str(self.maximum_seconds),
                    "--property=MemoryMax=" + str(operation.memory_bytes),
                    "--property=CPUQuota=" + str(operation.cpu_percent) + "%",
                    "--property=TasksMax=128",
                    "--property=LimitNOFILE=1024",
                    "--property=StandardInput=null",
                    "--property=StandardOutput=null",
                    "--property=StandardError=null",
                    "--setenv=HOME=" + str(self.executor.project_root),
                    "--setenv=PATH=/usr/bin:/bin",
                    "--setenv=LANG=C.UTF-8",
                    "--setenv=DISPLAY=" + environment["DISPLAY"],
                    "--setenv=XAUTHORITY=" + environment["XAUTHORITY"],
                    "--",
                    *operation.argv,
                ]
            )
        except Exception:
            # The start request may have reached PID 1. Keep its original ID;
            # recovery inspects that unit and never submits another launch.
            return self.journal.transition(
                selected["sessionId"],
                expected_sequence=retained["sequence"],
                state="outcome_unknown",
                reason="start_acknowledgement_missing_no_relaunch",
            )
        return self.status(selected["sessionId"])

    def _record(self, session_id: str) -> dict[str, Any]:
        record = self.journal.record(session_id)
        if record["unit"] != "potbot-ra-" + UUID(session_id).hex + ".service":
            raise ScopeDeniedError("Native application unit differs from its original identifier")
        return record

    def _retire(
        self, record: dict[str, Any], unit: dict[str, str], *, reason: str
    ) -> dict[str, Any]:
        session_id = record["session_id"]
        if unit.get("LoadState") == "loaded":
            self.executor.command(["/usr/bin/systemctl", "stop", record["unit"]])
            stopped = self.executor._unit(record["unit"])
            if stopped.get("MainPID") != "0" or stopped.get("ActiveState") not in {
                "inactive",
                "failed",
            }:
                raise StateMismatchError("Native application descendants have not retired")
        empty_cgroup(unit, record["unit"], kind="application")
        self.executor.journal.release_resources(self.journal.allocation(session_id))
        return self.journal.transition(
            session_id,
            expected_sequence=record["sequence"],
            state="closed",
            reason=reason,
        )

    def status(self, session_id: str) -> dict[str, Any]:
        record = self._record(session_id)
        current = self.journal.project(record)
        if record["state"] == "closed":
            return current
        if record["boot_id"] != self.executor.boot_id:
            # A new kernel proves the old cgroup is gone; it never authorizes
            # reconstructing a launch from retained intent.
            self.executor.journal.release_resources(self.journal.allocation(session_id))
            return self.journal.transition(
                session_id,
                expected_sequence=record["sequence"],
                state="closed",
                reason="target_restarted_no_relaunch",
            )
        unit = self.executor._unit(record["unit"])
        if unit.get("LoadState") == "not-found":
            empty_cgroup(unit, record["unit"], kind="application")
            if record["state"] == "outcome_unknown":
                return current
            if record["state"] == "running":
                self.executor.journal.release_resources(self.journal.allocation(session_id))
                return self.journal.transition(
                    session_id,
                    expected_sequence=record["sequence"],
                    state="closed",
                    reason="previously_running_unit_retired",
                )
            # A missing unit does not prove an unacknowledged start will never
            # reach PID 1. Keep its original reservation until that exact unit
            # is observed and retired, or a new kernel proves it cannot run.
            return self.journal.transition(
                session_id,
                expected_sequence=record["sequence"],
                state="outcome_unknown",
                reason="unit_absent_no_relaunch",
            )
        if unit.get("LoadState") != "loaded":
            raise StateMismatchError("Native application service state is unavailable")
        if unit.get("SubState") in {"exited", "dead", "failed"}:
            return self._retire(record, unit, reason="application_exited")
        if unit.get("ActiveState") == "active" and unit.get("SubState") == "running":
            pid = int(unit.get("MainPID", "0"))
            if pid < 1 or unit.get("ControlGroup") != "/system.slice/" + record["unit"]:
                raise StateMismatchError("Native application has no owned process group")
            if record["state"] != "running" or record["pid"] != pid:
                return self.journal.transition(
                    session_id,
                    expected_sequence=record["sequence"],
                    state="running",
                    reason="original_application_running",
                    pid=pid,
                )
        return current

    def stop(self, session_id: str, *, reason: str = "owner_requested_stop") -> dict[str, Any]:
        record = self._record(session_id)
        if record["state"] == "closed" or record["boot_id"] != self.executor.boot_id:
            return self.status(session_id)
        unit = self.executor._unit(record["unit"])
        if unit.get("LoadState") == "not-found":
            if record["state"] in {"intent", "outcome_unknown"}:
                raise StateMismatchError(
                    "The unacknowledged original start still requires reconciliation"
                )
            return self._retire(record, unit, reason="original_unit_absent")
        if unit.get("LoadState") != "loaded":
            raise StateMismatchError("Native application stop requires its original unit")
        return self._retire(record, unit, reason=reason)

    def tick(self, *, authority_valid: Any) -> None:
        now = datetime.now(UTC)
        for current in self.journal.active():
            record = self.journal.record(current["sessionId"])
            selected = launch(json.loads(record["launch"]))
            expired = (
                now - datetime.fromisoformat(record["created_at"])
            ).total_seconds() >= self.maximum_seconds
            if expired or not authority_valid(selected):
                self.stop(current["sessionId"], reason="application_lifetime_or_grant_expired")
            else:
                self.status(current["sessionId"])
