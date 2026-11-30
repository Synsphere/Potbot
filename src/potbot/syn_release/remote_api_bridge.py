"""One bounded Windows-to-managed-WSL call to the existing native route broker.

The bridge runs as the retained WSL operator user. It has no custody bridge,
database credentials, identity initialization or service-management operation.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import secrets
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import (
    CapabilityUnavailableError,
    DomainError,
    IndeterminateExecutionError,
    ScopeDeniedError,
)
from potbot.domain.live_controls import digest, identity
from potbot.domain.remote_provisioning import document as bridge_document
from potbot.domain.serialization import canonical_json
from potbot.syn_release.contracts import document, fields
from potbot.syn_release.host import DISTRO, WslOperatorHost, run_host, windows_environment
from potbot.syn_release.remote_broker import NativeRouteProxy
from potbot.syn_release.wsl_controller import _controller_receipt
from potbot.tools.native_remote_profile import NativeRemoteProfile, read_cohort
from potbot.tools.remote_release_material import read_regular

CONFIG = "potbot.native-api-bridge/1"
REQUEST = "potbot.native-api-bridge-request/1"
RESPONSE = "potbot.native-api-bridge-result/1"
LIMIT = 1_048_576


@dataclass(frozen=True)
class BridgeSettings:
    value: dict[str, Any]

    @classmethod
    def parse(cls, value: Any, context: WorkspaceContext) -> BridgeSettings:
        selected = fields(
            value,
            {
                "profile",
                "workspace_id",
                "principal_id",
                "installation_id",
                "controller_sha256",
                "cohort",
                "cohort_sha256",
            },
        )
        if (
            selected["profile"] != CONFIG
            or selected["workspace_id"] != str(context.workspace_id)
            or selected["principal_id"] != str(context.principal_id)
            or not isinstance(selected["installation_id"], str)
            or not re.fullmatch("[0-9a-f]{32}", selected["installation_id"])
        ):
            raise ScopeDeniedError("Native API bridge differs from its retained Home installation")
        for key in ("controller_sha256", "cohort_sha256"):
            digest(selected[key])
        name = selected["cohort"]
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"/[A-Za-z0-9_./-]{1,230}", name)
            or str(PurePosixPath(name)) != name
            or ".." in PurePosixPath(name).parts
        ):
            raise ScopeDeniedError("Native API bridge needs its exact installed Linux cohort")
        return cls(selected)


class WindowsNativeApiBridge:
    def __init__(
        self, context: WorkspaceContext, settings: BridgeSettings, manager: Any = None
    ) -> None:
        self.context, self.settings = context, settings
        self.manager = WslOperatorHost() if manager is None else manager

    @classmethod
    def read(cls, path: Path, context: WorkspaceContext) -> WindowsNativeApiBridge:
        if sys.platform != "win32":
            raise CapabilityUnavailableError("The managed native API bridge requires Windows")
        return cls(context, BridgeSettings.parse(document(read_regular(path, 4096)), context))

    def _exchange(self, message: dict[str, Any], *, effect: bool = False) -> Any:
        selected = self.settings.value
        expected = _controller_receipt(selected["controller_sha256"])
        record = self.manager._read_receipt()
        if (
            record.get("installation_id") != selected["installation_id"]
            or record.get("state") != "ready"
            or record.get("controller") != expected
            or "pending_controller_sha256" in record
            or record.get("setup_phase") is not None
            or record.get("restart_required") is True
        ):
            raise ScopeDeniedError(
                "The retained native API controller needs explicit reconciliation"
            )
        running = run_host([self.manager.wsl, "--list", "--running", "--quiet"], timeout=5)
        if DISTRO.casefold() not in {line.strip().casefold() for line in running.splitlines()}:
            raise CapabilityUnavailableError(
                "Start the retained native host before using its API bridge"
            )
        nonce = secrets.token_hex(32)
        packet = {
            "schema": REQUEST,
            "nonce": nonce,
            "workspace_id": str(self.context.workspace_id),
            "principal_id": str(self.context.principal_id),
            "message": message,
        }
        raw = canonical_json(packet).encode()
        if len(raw) > 65536:
            raise ScopeDeniedError("Native API bridge request exceeds its bound")
        command = self.manager.command(
            expected["python"],
            [
                "-I",
                "-B",
                "-m",
                "potbot.syn_release.remote_api_bridge",
                "--cohort",
                selected["cohort"],
                "--cohort-sha256",
                selected["cohort_sha256"],
            ],
        )
        try:
            result = subprocess.run(
                command,
                input=raw,
                capture_output=True,
                timeout=25,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                env=windows_environment(),
            )
            if result.returncode != 0 or len(result.stdout) > LIMIT or len(result.stderr) > 4096:
                raise ValueError
            reply = fields(
                bridge_document(result.stdout, LIMIT), {"schema", "nonce", "ok", "value", "error"}
            )
            if (
                reply["schema"] != RESPONSE
                or reply["nonce"] != nonce
                or type(reply["ok"]) is not bool
            ):
                raise ValueError
        except (OSError, subprocess.TimeoutExpired, ValueError, DomainError):
            if effect:
                raise IndeterminateExecutionError(
                    "Native API bridge reply was not confirmed"
                ) from None
            raise CapabilityUnavailableError(
                "Native API profile observation is unavailable"
            ) from None
        if reply["ok"] is not True:
            if reply["error"] == "outcome_unknown":
                raise IndeterminateExecutionError("Native API action needs its original receipt")
            raise ScopeDeniedError("The selected native API route is unavailable in this scope")
        if reply["error"] is not None:
            raise ScopeDeniedError("Native API bridge returned an inconsistent result")
        return reply["value"]

    def profile(self, node_id: str) -> NativeRemoteProfile:
        identity(node_id)
        return self._observed_profile(
            node_id, self._exchange({"kind": "profile", "node_id": node_id})
        )

    def profiles(self) -> tuple[NativeRemoteProfile, ...]:
        result = self._exchange({"kind": "profiles"})
        if type(result) is not list or not 1 <= len(result) <= 12:
            raise ScopeDeniedError("Native API returned an invalid Home profile cohort")
        profiles = []
        for item in result:
            selected = fields(item, {"value", "sha256"})
            if type(selected["value"]) is not dict:
                raise ScopeDeniedError("Native API returned an invalid Home profile")
            node_id = selected["value"].get("node_id")
            if not isinstance(node_id, str):
                raise ScopeDeniedError("Native API profile requires an exact node identity")
            identity(node_id)
            profiles.append(self._observed_profile(node_id, selected))
        if len({item.value["node_id"] for item in profiles}) != len(profiles):
            raise ScopeDeniedError("Native API returned ambiguous Home node profiles")
        return tuple(profiles)

    def _observed_profile(self, node_id: str, result: Any) -> NativeRemoteProfile:
        result = fields(result, {"value", "sha256"})
        value = result["value"]
        if (
            type(value) is not dict
            or value.get("workspace_id") != str(self.context.workspace_id)
            or value.get("principal_id") != str(self.context.principal_id)
            or value.get("node_id") != node_id
            or hashlib.sha256(canonical_json(value).encode()).hexdigest() != result["sha256"]
        ):
            raise ScopeDeniedError("Native API profile differs from its exact Home selection")
        # The Linux controller already performed complete Root-file and native
        # policy validation. Do not reinterpret POSIX paths or custody on Windows.
        return NativeRemoteProfile(value, result["sha256"], bridge=self)

    def request(self, profile: NativeRemoteProfile, operation: str, params: dict[str, Any]) -> Any:
        if profile.context != self.context or profile.bridge is not self:
            raise ScopeDeniedError("Native API bridge cannot change its selected Home profile")
        if operation not in {"health", "status", "grant", "call"} or type(params) is not dict:
            raise ScopeDeniedError("Native API bridge does not expose that local operation")
        return self._exchange(
            {
                "kind": "request",
                "node_id": profile.value["node_id"],
                "profile_sha256": profile.sha256,
                "operation": operation,
                "params": params,
            },
            effect=True,
        )


def native_request(packet: Any, cohort: Path, cohort_sha256: str) -> dict[str, Any]:
    nonce = ""
    response: dict[str, Any] = {
        "schema": RESPONSE,
        "nonce": nonce,
        "ok": False,
        "value": None,
        "error": "scope_denied",
    }
    try:
        selected = fields(packet, {"schema", "nonce", "workspace_id", "principal_id", "message"})
        nonce = selected["nonce"]
        if (
            selected["schema"] != REQUEST
            or not isinstance(nonce, str)
            or not re.fullmatch("[0-9a-f]{64}", nonce)
        ):
            raise ScopeDeniedError("Invalid native API request commitment")
        response["nonce"] = nonce
        identity(selected["workspace_id"])
        identity(selected["principal_id"])
        context = WorkspaceContext(UUID(selected["workspace_id"]), UUID(selected["principal_id"]))
        message = selected["message"]
        if type(message) is not dict or message.get("kind") not in {
            "profile",
            "profiles",
            "request",
        }:
            raise ScopeDeniedError("Invalid native API operation")
        shapes = {
            "profile": {"kind", "node_id"},
            "profiles": {"kind"},
            "request": {"kind", "node_id", "profile_sha256", "operation", "params"},
        }
        message = fields(message, shapes[message["kind"]])
        profiles = [item for item in read_cohort(cohort, cohort_sha256) if item.context == context]
        if not profiles or len({item.value["node_id"] for item in profiles}) != len(profiles):
            raise ScopeDeniedError("No unique installed Home cohort matches this API selection")
        value: Any
        if message["kind"] == "profiles":
            value = [{"value": item.value, "sha256": item.sha256} for item in profiles]
        else:
            identity(message["node_id"])
            matches = [item for item in profiles if item.value["node_id"] == message["node_id"]]
            if len(matches) != 1:
                raise ScopeDeniedError("No unique installed node matches this API selection")
            profile = matches[0]
            if message["kind"] == "profile":
                value = {"value": profile.value, "sha256": profile.sha256}
            else:
                if (
                    message["profile_sha256"] != profile.sha256
                    or message["operation"] not in {"health", "status", "grant", "call"}
                    or type(message["params"]) is not dict
                ):
                    raise ScopeDeniedError("Native API profile or operation changed")
                value = NativeRouteProxy(profile)._request(message["operation"], message["params"])
        response.update(ok=True, value=value, error=None)
    except IndeterminateExecutionError:
        response["error"] = "outcome_unknown"
    except Exception:
        # Never return file, custody, SQL, stderr or network exception text.
        pass
    return response


def main(argv: Any = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cohort", type=Path, required=True)
    parser.add_argument("--cohort-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        if sys.platform != "linux":
            raise CapabilityUnavailableError("The native API receiver requires its Linux host")
        raw = sys.stdin.buffer.read(65537)
        result = native_request(document(raw, canonical_only=True), args.cohort, args.cohort_sha256)
        output = canonical_json(result).encode()
        if len(output) > LIMIT:
            raise ValueError
        sys.stdout.buffer.write(output)
        return 0
    except Exception:
        sys.stdout.buffer.write(
            canonical_json(
                {
                    "schema": RESPONSE,
                    "nonce": "",
                    "ok": False,
                    "value": None,
                    "error": "scope_denied",
                }
            ).encode()
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
