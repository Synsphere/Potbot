"""Explicit Root-installed native route and recipe configuration.

Only public assignment/installation pins live here. Credential unlock and Syn
adoption remain in Syn's native terminal and credential service.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError
from potbot.domain.live_controls import digest, identity
from potbot.domain.serialization import canonical_json
from potbot.syn_release.contracts import document, fields
from potbot.syn_release.native_client import native_client
from potbot.syn_release.remote_broker import broker_access
from potbot.syn_release.remote_route import NativeHostPins, NativeRemoteRoute
from potbot.tools.native_workspace_executor import NativeOperation


def protected_bytes(path: Path, maximum: int = 65536) -> bytes:
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ScopeDeniedError("Native profile requires a canonical Root-installed file")
    for parent in path.parents:
        info = parent.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ScopeDeniedError("Native profile has a writable parent")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as source:
        before = os.fstat(source.fileno())
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != 0
            or before.st_mode & 0o022
            or before.st_nlink != 1
            or not 0 < before.st_size <= maximum
        ):
            raise ScopeDeniedError("Native profile is unbounded, redirected or writable")
        raw = source.read(maximum + 1)
        after = os.fstat(source.fileno())
        names = (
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
        if len(raw) > maximum or any(
            getattr(before, name) != getattr(after, name) for name in names
        ):
            raise ScopeDeniedError("Native profile changed while reading")
        current = path.lstat()
        if (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino):
            raise ScopeDeniedError("Native profile was replaced while reading")
        return raw


def host_pins(value: Any) -> NativeHostPins:
    selected = fields(
        value,
        {
            "socket_path",
            "owner_uid",
            "policy",
            "node_sha256",
            "operator_sha256",
            "version",
            "configuration_sha256",
            "assignment_sha256",
            "group_id",
            "group_epoch",
        },
    )
    policy = native_client("native_host").policy

    checked = policy(selected["policy"])
    if type(selected["owner_uid"]) is not int or selected["owner_uid"] != checked["owner_uid"]:
        raise ScopeDeniedError("Native IPC owner differs from the enrolled policy")
    for key in ("node_sha256", "operator_sha256", "configuration_sha256", "assignment_sha256"):
        digest(selected[key])
    if selected["operator_sha256"] != checked["expected_operator"]:
        raise ScopeDeniedError("Native policy and selected operator differ")
    identity(selected["group_id"])
    if type(selected["group_epoch"]) is not int or selected["group_epoch"] < 1:
        raise ScopeDeniedError("Native group epoch is invalid")
    if not isinstance(selected["version"], str) or not re.fullmatch(
        r"[0-9][A-Za-z0-9.+-]{0,79}", selected["version"]
    ):
        raise ScopeDeniedError("Native runtime version pin is invalid")
    socket = Path(selected["socket_path"])
    if not socket.is_absolute() or str(socket) != selected["socket_path"] or ".." in socket.parts:
        raise ScopeDeniedError("Native IPC requires a canonical absolute socket")
    return NativeHostPins(**{**selected, "policy": checked, "socket_path": socket})


@dataclass(frozen=True)
class NativeRemoteProfile:
    value: dict[str, Any]
    sha256: str
    bridge: Any = field(default=None, repr=False, compare=False)

    @property
    def context(self) -> WorkspaceContext:
        return WorkspaceContext(UUID(self.value["workspace_id"]), UUID(self.value["principal_id"]))

    @classmethod
    def read(cls, path: Path) -> NativeRemoteProfile:
        raw = protected_bytes(path)
        selected = cls.parse(document(raw))
        if canonical_json(selected.value).encode() != raw:
            raise ScopeDeniedError("Native remote profile must retain exact canonical bytes")
        return selected

    @classmethod
    def parse(cls, value: Any) -> NativeRemoteProfile:
        selected = fields(
            value,
            {
                "profile",
                "workspace_id",
                "principal_id",
                "node_id",
                "source_node_id",
                "target_workspace_id",
                "target_owner_principal_id",
                "prepare_receipt_sha256",
                "manifest_sha256",
                "environment_sha256",
                "broker_socket",
                "grant_id",
                "target_services_sha256",
                "route",
                "agents",
                "operations",
            }
            | ({"broker_client"} if type(value) is dict and "broker_client" in value else set()),
        )
        broker_access(selected)
        if selected["profile"] != "potbot.native-remote-home/1":
            raise ScopeDeniedError("Unknown native remote Home profile")
        for key in (
            "workspace_id",
            "principal_id",
            "node_id",
            "source_node_id",
            "target_workspace_id",
            "target_owner_principal_id",
            "grant_id",
        ):
            identity(selected[key])
        for key in ("prepare_receipt_sha256", "manifest_sha256", "environment_sha256"):
            digest(selected[key])
        if selected["target_services_sha256"] is not None:
            digest(selected["target_services_sha256"])
        endpoint = Path(selected["broker_socket"])
        if (
            not endpoint.is_absolute()
            or ".." in endpoint.parts
            or str(endpoint) != selected["broker_socket"]
            or len(str(endpoint).encode()) > 100
        ):
            raise ScopeDeniedError("Native route broker requires a bounded absolute Unix endpoint")
        route = fields(
            selected["route"],
            {
                "local",
                "remote",
                "scope",
                "relay_socket",
                "relay_peer_id",
                "remote_peer_id",
                "relay_configuration_sha256",
            },
        )
        local, remote = host_pins(route["local"]), host_pins(route["remote"])
        if (
            local.policy["workspace_id"] != selected["workspace_id"]
            or local.policy["node_id"] != selected["source_node_id"]
            or remote.policy["workspace_id"] != selected["target_workspace_id"]
            or remote.policy["node_id"] != selected["node_id"]
        ):
            raise ScopeDeniedError("Native route and workspace registrations differ")
        if (
            type(selected["agents"]) is not list
            or not 1 <= len(selected["agents"]) <= 8
            or len(set(selected["agents"])) != len(selected["agents"])
        ):
            raise ScopeDeniedError("Native remote profile needs distinct admitted Agents")
        for agent in selected["agents"]:
            identity(agent)
        if type(selected["operations"]) is not list or len(selected["operations"]) > 32:
            raise ScopeDeniedError("Native remote profile has too many installed recipes")
        seen = set()
        for raw in selected["operations"]:
            op = fields(
                raw,
                {
                    "native",
                    "operation_ref",
                    "input_type_ref",
                    "output_type_ref",
                    "repository_sha256",
                    "name",
                    "version",
                    "kind",
                    "model_deployment",
                },
            )
            native = NativeOperation(
                **{
                    **fields(op["native"], set(NativeOperation.__dataclass_fields__)),
                    "argv": tuple(op["native"]["argv"]),
                }
            )
            digest(op["repository_sha256"])
            if (
                native.environment_sha256 != selected["environment_sha256"]
                or native.operation_id in seen
            ):
                raise ScopeDeniedError(
                    "Native recipe differs from its environment or repeats an operation"
                )
            seen.add(native.operation_id)
            for key in ("operation_ref", "input_type_ref", "output_type_ref", "name", "version"):
                if (
                    not isinstance(op[key], str)
                    or not 1 <= len(op[key]) <= 240
                    or any(ord(char) < 32 for char in op[key])
                ):
                    raise ScopeDeniedError("Native recipe public metadata is invalid")
            if (
                op["kind"] not in {"tool", "model", "application"}
                or native.permission
                != {"tool": "tool.execute", "model": "model.invoke", "application": "apps.launch"}[
                    op["kind"]
                ]
            ):
                raise ScopeDeniedError("Native recipe kind and required permission differ")
            if op["model_deployment"] is not None:
                from potbot.controller.model_reasoning_results import deployment_from_content

                deployment_from_content(op["model_deployment"])
            if (op["kind"] == "model") != (op["model_deployment"] is not None):
                raise ScopeDeniedError("Native model recipes require exact deployment pins")
        return cls(selected, hashlib.sha256(canonical_json(selected).encode()).hexdigest())

    def route(self, *, target: bool = False) -> NativeRemoteRoute:
        selected = self.value["route"]
        # Target profiles are installed with their own local/remote orientation;
        # do not infer or swap a target's independently pinned PeerID/config.
        if target:
            raise ScopeDeniedError(
                "The target requires its separately installed native route profile"
            )
        return NativeRemoteRoute(
            local=host_pins(selected["local"]),
            remote=host_pins(selected["remote"]),
            **{
                **{
                    key: selected[key]
                    for key in (
                        "scope",
                        "relay_peer_id",
                        "remote_peer_id",
                        "relay_configuration_sha256",
                    )
                },
                "relay_socket": Path(selected["relay_socket"]),
            },
        )


def read_cohort(path: Path, expected_sha256: str | None = None) -> tuple[NativeRemoteProfile, ...]:
    raw = protected_bytes(path)
    if expected_sha256 is not None:
        digest(expected_sha256)
        if hashlib.sha256(raw).hexdigest() != expected_sha256:
            raise ScopeDeniedError("The installed native profile cohort changed")
    cohort = fields(document(raw), {"profile", "profiles"})
    if (
        cohort["profile"] != "potbot.remote-cog-cohort/1"
        or type(cohort["profiles"]) is not list
        or not 1 <= len(cohort["profiles"]) <= 12
        or any(not isinstance(item, str) for item in cohort["profiles"])
        or len(set(cohort["profiles"])) != len(cohort["profiles"])
    ):
        raise ScopeDeniedError("The native remote profile cohort is invalid")
    return tuple(NativeRemoteProfile.read(Path(item)) for item in cohort["profiles"])
