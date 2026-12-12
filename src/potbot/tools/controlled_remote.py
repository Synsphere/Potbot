"""Authority for the sole native execution exception, on a dedicated remote target.

The machine owner installs one host-wide assignment during provisioning. A
grant, a remote address, or even a prepared project on a shared host cannot
stand in for this independent, Root-owned assignment.
"""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from potbot.domain.errors import ScopeDeniedError
from potbot.tools import native_remote_services as services

ASSIGNMENT = services.ROOT / "controlled-workspace.json"


@dataclass(frozen=True)
class ControlledRemote:
    profile: Path
    profile_sha256: str
    node: str
    workspace: str
    source_node: str
    source_workspace: str
    project: Path
    environment: str

    @classmethod
    def from_target(cls, path: Path, raw: bytes) -> ControlledRemote:
        target = json.loads(raw)
        value = cls(
            path,
            hashlib.sha256(raw).hexdigest(),
            services.identifier(target["node_id"]),
            services.identifier(target["workspace_id"]),
            services.identifier(target["source_node_id"]),
            services.identifier(target["source_workspace_id"]),
            Path(target["executor"]["project_root"]),
            services.digest(target["environment_sha256"]),
        )
        if (
            target["profile"] != "potbot.native-remote-target/1"
            or value.node == value.source_node
            or value.workspace == value.source_workspace
        ):
            raise ScopeDeniedError("Native execution requires a distinct provisioned remote target")
        value.require()
        return value

    def require(self, scope: dict[str, Any] | None = None) -> None:
        if scope is not None and (
            scope.get("targetNodeId") != self.node
            or scope.get("targetWorkspaceId") != self.workspace
            or scope.get("sourceNodeId") != self.source_node
            or scope.get("sourceWorkspaceId") != self.source_workspace
        ):
            raise ScopeDeniedError("Native operation is outside the assigned remote workspace")
        try:
            self._verify()
        except Exception as exc:
            raise ScopeDeniedError(
                "Fully controlled remote workspace proof unavailable or stale"
            ) from exc

    def _verify(self) -> None:
        if sys.platform != "linux":
            raise ValueError("Linux target required")
        from potbot.tools import remote_prepare_program as prepare

        assignment = services.protected(ASSIGNMENT, maximum=2048)
        selected = json.loads(assignment)
        attempt = services.identifier(selected["attempt_id"])
        service_pin = services.digest(selected["services_sha256"])
        # A single well-known file for the entire machine. Copying it to a
        # second host or switching the target profile invalidates its binding.
        expected = {
            "profile": "potbot.fully-controlled-remote-workspace/1",
            "attempt_id": attempt,
            "node_id": self.node,
            "workspace_id": self.workspace,
            "machine_id_sha256": hashlib.sha256(
                services.protected(Path("/etc/machine-id"), maximum=128)
            ).hexdigest(),
            "runner_sha256": self.profile_sha256,
            "services_sha256": service_pin,
        }
        if assignment != services.canonical(expected):
            raise ValueError("Dedicated host assignment changed")
        service = services.load(services.ROOT / (self.node + ".json"), service_pin)
        if (
            service["node_id"] != self.node
            or service["workspace_id"] != self.workspace
            or service["environment_sha256"] != self.environment
            or service["runner_profile"] != str(self.profile)
            or hashlib.sha256(services.protected(self.profile)).hexdigest() != self.profile_sha256
        ):
            raise ValueError("Registered remote workspace changed")
        directory = prepare.JOURNAL / self.node
        prepare.directory(directory, 0o700, create=False)
        state = prepare.private_read(directory / (attempt + ".json"))
        if (
            state["phase"] != "prepared"
            or state["attemptId"] != attempt
            or state["manifestSha256"] != service["manifest_sha256"]
            or prepare.sha(prepare.result_receipt(state)) != service["prepare_receipt_sha256"]
            or state["bootId"]
            != Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        ):
            raise ValueError("Host preparation is incomplete or no longer current")
        prepare.verify_resources(state, self.project, self.node, self.workspace)
