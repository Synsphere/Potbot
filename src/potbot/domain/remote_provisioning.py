"""Exact public reviews and protected native SSH/bootstrap receipts."""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import UTC, datetime
from typing import Any

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.live_controls import digest, identity
from potbot.domain.remote_workspaces import RemoteNode, _native_root
from potbot.domain.serialization import canonical_json, content_hash
from potbot.tools.remote_planning import plan_from_value, public_uuid
from potbot.tools.remote_preflight import HostObservation, ReleasePin

SCHEMA = "potbot-remote-provisioning/v1"
OPERATION = "remote_provisioning/v1"
STATES = {
    "requested",
    "accepted",
    "inspected",
    "preparing",
    "prepared",
    "blocked",
    "awaiting_unlock",
    "needs_reconciliation",
}
TERMINAL = STATES - {"requested", "accepted", "preparing"}


def document(raw: bytes, maximum: int = 131_072) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, item in pairs:
            if key in result:
                raise ValueError
            result[key] = item
        return result

    try:
        if not 0 < len(raw) <= maximum:
            raise ValueError
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=unique,
            parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()),
        )
        if type(value) is not dict:
            raise ValueError
        return value
    except (ValueError, UnicodeError, RecursionError):
        raise InvalidInputError("A bounded unambiguous public document is required") from None


def registration(value: Any) -> RemoteNode:
    try:
        row = dict(value)
        for key in ("id", "workspace_id", "owner_principal_id"):
            row[key] = public_uuid(row[key])
        return RemoteNode(**row)
    except (ValueError, TypeError, KeyError):
        raise InvalidInputError("An exact public node registration is required") from None


def scoped_node(context: WorkspaceContext, value: Any) -> RemoteNode:
    node = registration(value)
    if (node.workspace_id, node.owner_principal_id) != (context.workspace_id, context.principal_id):
        raise ScopeDeniedError("The remote node belongs to another workspace or owner")
    return node


def review(value: Any, context: WorkspaceContext | None = None) -> dict[str, Any]:
    try:
        if type(value) is not dict or value.get("confirm") is not True:
            raise ValueError
        identity(value["requestId"])
        action = value["action"]
        common = {"requestId", "action", "confirm"}
        if action == "inspect":
            if set(value) != common | {"input"} or set(value["input"]) != {"node", "project_root"}:
                raise ValueError
            node = registration(value["input"]["node"])
            _native_root(value["input"]["project_root"])
        elif action == "prepare":
            if set(value) != common | {
                "input",
                "manifestSha256",
                "inspectionRequestId",
                "inspectionSha256",
            }:
                raise ValueError
            plan = plan_from_value(value["input"])
            node = registration(plan["manifest"]["node"])
            if plan["manifest_sha256"] != digest(value["manifestSha256"]):
                raise ValueError
            identity(value["inspectionRequestId"])
            digest(value["inspectionSha256"])
            if context and plan["manifest"]["target_workspace_id"] == str(context.workspace_id):
                raise ValueError
        elif action in {"reconcile", "resume"}:
            expected = common | {"sourceRequestId", "sourceReviewSha256"}
            if action == "resume":
                expected |= {"checkpointSha256"}
                digest(value["checkpointSha256"])
            if set(value) != expected:
                raise ValueError
            identity(value["sourceRequestId"])
            if value["sourceRequestId"] == value["requestId"]:
                raise ValueError
            digest(value["sourceReviewSha256"])
            node = None
        else:
            raise ValueError
        if (
            context
            and node
            and (node.workspace_id, node.owner_principal_id)
            != (context.workspace_id, context.principal_id)
        ):
            raise ScopeDeniedError("The remote review belongs to another workspace or owner")
        raw = canonical_json(value)
        if len(raw.encode()) > 131_072:
            raise ValueError
        return dict(json.loads(raw))
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise InvalidInputError(
            "An exact confirmed SSH or preparation review is required"
        ) from None


def proof(context: WorkspaceContext, value: Any, token: str) -> str:
    if not isinstance(token, str) or not 32 <= len(token) <= 4096:
        raise InvalidInputError("The native setup capability is unavailable")
    payload = [
        OPERATION,
        str(context.workspace_id),
        str(context.principal_id),
        review(value, context),
    ]
    return hmac.new(token.encode(), canonical_json(payload).encode(), hashlib.sha256).hexdigest()


def timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or len(value) > 48:
        raise InvalidInputError("An explicit observation time is required")
    try:
        result = datetime.fromisoformat(value)
        if result.utcoffset() is None:
            raise ValueError
        return result
    except ValueError:
        raise InvalidInputError("An explicit observation time is required") from None


def inspection(
    value: Any, node: RemoteNode, root: str, *, now: datetime | None = None
) -> dict[str, Any]:
    expected = {
        "schema",
        "registrationSha256",
        "projectRoot",
        "observation",
        "nonce",
        "observedAt",
        "expiresAt",
        "sshFingerprint",
        "authenticatedSSH",
        "remoteRouteQualified",
    }
    try:
        if (
            type(value) is not dict
            or set(value) != expected
            or value["schema"] != "potbot.ssh-inspection/1"
            or value["registrationSha256"] != content_hash(node.to_dict())
            or value["projectRoot"] != root
            or value["sshFingerprint"] != node.ssh_fingerprint
            or value["authenticatedSSH"] is not True
            or value["remoteRouteQualified"] is not False
        ):
            raise ValueError
        digest(value["nonce"])
        HostObservation(**value["observation"])
        started, expires = timestamp(value["observedAt"]), timestamp(value["expiresAt"])
        if not 0 < (expires - started).total_seconds() <= 300:
            raise ValueError
        if now and (now.tzinfo is None or not started <= now.astimezone(UTC) < expires):
            raise ValueError
        return dict(json.loads(canonical_json(value)))
    except (ValueError, TypeError, KeyError, AttributeError):
        raise InvalidInputError(
            "The authenticated SSH inspection is changed, stale or invalid"
        ) from None


def inspection_for_prepare(
    value: dict[str, Any], receipt: dict[str, Any], context: WorkspaceContext, now: datetime
) -> None:
    accepted = review(value, context)
    node = scoped_node(context, accepted["input"]["node"])
    observation = inspection(receipt, node, accepted["input"]["project_root"], now=now)
    if (
        content_hash(observation) != accepted["inspectionSha256"]
        or observation["observation"] != accepted["input"]["observation"]
    ):
        raise InvalidInputError("Review the exact facts from the authenticated inspection")


def public_progress(raw: Any, accepted: Any, context: WorkspaceContext) -> dict[str, Any]:
    value = review(accepted, context)
    try:
        keys = {
            "schema",
            "workspaceId",
            "principalId",
            "requestId",
            "review",
            "reviewSha256",
            "state",
            "reason",
            "receipt",
            "receiptSha256",
            "recordedAt",
        }
        if (
            type(raw) is not dict
            or set(raw) != keys
            or raw["schema"] != SCHEMA
            or raw["workspaceId"] != str(context.workspace_id)
            or raw["principalId"] != str(context.principal_id)
            or raw["requestId"] != value["requestId"]
            or raw["review"] != value
            or raw["reviewSha256"] != content_hash(value)
            or raw["state"] not in STATES
        ):
            raise ValueError
        reason = raw["reason"]
        if (
            not isinstance(reason, str)
            or not 1 <= len(reason) <= 100
            or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789_" for c in reason)
        ):
            raise ValueError
        timestamp(raw["recordedAt"])
        receipt = raw["receipt"]
        if receipt is not None:
            if (
                type(receipt) is not dict
                or len(canonical_json(receipt).encode()) > 65_536
                or raw["receiptSha256"] != content_hash(receipt)
            ):
                raise ValueError
            if raw["state"] == "inspected":
                if value["action"] != "inspect":
                    raise ValueError
                inspection(
                    receipt, registration(value["input"]["node"]), value["input"]["project_root"]
                )
            elif set(receipt) != {
                "schema",
                "attemptId",
                "manifestSha256",
                "checkpointSha256",
                "phase",
                "bootId",
                "packages",
                "runtimeQualified",
                "capabilityReadiness",
                "servicesActivated",
            }:
                raise ValueError
            elif (
                receipt["schema"] != "potbot.native-prepare-receipt/1"
                or receipt["runtimeQualified"] is not False
                or receipt["servicesActivated"] is not False
                or receipt["capabilityReadiness"] != {"tools": False, "models": False, "gui": False}
            ):
                raise ValueError
            else:
                identity(receipt["attemptId"])
                digest(receipt["manifestSha256"])
                digest(receipt["checkpointSha256"])
                identity(receipt["bootId"])
                if value["action"] == "inspect" or receipt["phase"] not in {
                    "not_started",
                    "accepted",
                    "accounts",
                    "directories",
                    "installing",
                    "prepared",
                }:
                    raise ValueError
                if type(receipt["packages"]) is not list or len(receipt["packages"]) > 2:
                    raise ValueError
                components = set()
                for package in receipt["packages"]:
                    if type(package) is not dict or "installedTreeSha256" not in package:
                        raise ValueError
                    digest(package["installedTreeSha256"])
                    selected = ReleasePin(
                        **{
                            key: item
                            for key, item in package.items()
                            if key != "installedTreeSha256"
                        }
                    )
                    if selected.component in components:
                        raise ValueError
                    components.add(selected.component)
                if (
                    (receipt["phase"] == "prepared") != (raw["state"] == "prepared")
                    or receipt["phase"] == "prepared"
                    and components != {"syn", "potbot-runner"}
                ):
                    raise ValueError
                if value["action"] == "prepare":
                    if (
                        receipt["manifestSha256"] != value["manifestSha256"]
                        or receipt["bootId"] != value["input"]["observation"]["boot_id"]
                    ):
                        raise ValueError
                    for package in receipt["packages"]:
                        if {
                            key: item
                            for key, item in package.items()
                            if key != "installedTreeSha256"
                        } not in value["input"]["releases"]:
                            raise ValueError
        elif raw["receiptSha256"] is not None or raw["state"] in {"inspected", "prepared"}:
            raise ValueError
        return dict(json.loads(canonical_json(raw)))
    except (ValueError, TypeError, KeyError, AttributeError):
        raise InvalidInputError("The scoped provisioning progress is invalid") from None
