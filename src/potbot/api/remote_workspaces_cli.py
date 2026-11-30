"""Native probe/plan commands and an explicit operator-only revocation handoff."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from potbot.domain.errors import DomainError, InvalidInputError
from potbot.tools.remote_planning import plan_from_value
from potbot.tools.remote_preflight import observation_receipt


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise InvalidInputError("Duplicate JSON keys are not allowed in reviewed plans.")
        result[key] = value
    return result


def _constant(value: str) -> Any:
    raise InvalidInputError("Nonfinite JSON values are not allowed in reviewed plans.")


def _public_uuid(value: Any) -> UUID:
    if not isinstance(value, str):
        raise InvalidInputError("Public workspace and node identities must be UUID strings.")
    return UUID(value)


def plan_from_file(path: Path) -> dict[str, Any]:
    with path.open("rb") as source:
        raw = source.read(65_537)
    if len(raw) > 65_536:
        raise InvalidInputError("A provisioning plan input cannot exceed 64 KiB.")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant)
    return plan_from_value(value)


def main(argv: Sequence[str] | None = None) -> int:
    if argv and argv[0] == "supervise-node":
        from potbot.tools.node_supervisor import main as supervise

        return supervise(argv[1:])
    if argv and argv[0] == "process-provisioning":
        from potbot.tools.remote_provisioner import main as process_provisioning

        return process_provisioning(argv[1:])
    if argv and argv[0] == "process-connections":
        from potbot.tools.remote_connector import main as process_connections

        return process_connections(argv[1:])
    if argv and argv[0] == "run-gui":
        from potbot.tools.native_gui_service import main as run_gui

        return run_gui(argv[1:])
    if argv and argv[0] == "run-native":
        from potbot.tools.remote_workspace_runner import main as run_native

        return run_native(argv[1:])
    parser = argparse.ArgumentParser(prog="potbot remote-workspace")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("probe", help="print native facts on this host without changing it")
    commands.add_parser("supervise-node", help="manage one native node worker service")
    commands.add_parser(
        "process-provisioning",
        help="process reviewed SSH and bootstrap requests as the native operator",
    )
    commands.add_parser(
        "process-connections",
        help="consume reviewed Connect requests with installed native Syn pins",
    )
    commands.add_parser(
        "run-native", help="run an installed target-native Syn controller without a Home database"
    )
    commands.add_parser("run-gui", help="run the installed separate native display service")
    services = commands.add_parser(
        "native-services",
        help="review or explicitly install/start protected target-native services",
    )
    services.add_argument("--profile", type=Path, required=True)
    services.add_argument("--profile-sha256", required=True)
    services.add_argument("--action", choices=("review", "install", "activate"), default="review")
    services.add_argument("--confirm", action="store_true")
    for name in ("bind-ssh", "inspect-ssh"):
        ssh = commands.add_parser(
            name,
            help="bind a native SSH identity reference"
            if name == "bind-ssh"
            else "inspect a pinned host using its native identity",
        )
        ssh.add_argument("--input", type=Path, required=True)
        ssh.add_argument("--credential-profile")
        if name == "bind-ssh":
            identity = ssh.add_mutually_exclusive_group(required=True)
            identity.add_argument("--identity-file", type=Path)
            identity.add_argument("--agent-public-key", type=Path)
            ssh.add_argument("--confirm", action="store_true", required=True)
    plan = commands.add_parser("plan", help="build a deterministic plan from supplied public facts")
    plan.add_argument("--input", type=Path, required=True)
    revoke = commands.add_parser(
        "apply-revocation", help="apply one reviewed intent using native admin credentials"
    )
    revoke.add_argument("--workspace-id", type=UUID, required=True)
    revoke.add_argument("--owner-principal-id", type=UUID, required=True)
    revoke.add_argument("--request-id", type=UUID, required=True)
    revoke.add_argument("--schema", default="potbot")
    revoke.add_argument("--confirm", required=True, action="store_true")
    inventory = commands.add_parser(
        "inventory", help="inspect explicit project roots without loading or executing"
    )
    inventory.add_argument("--profile", type=Path, required=True)
    inventory.add_argument("--workspace-id", type=UUID, required=True)
    inventory.add_argument("--kind", choices=("models", "tools"), required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "native-services":
            import hashlib
            import os
            import sys

            from potbot.domain.errors import CapabilityUnavailableError
            from potbot.tools import native_remote_services

            if sys.platform != "linux" or os.getuid() != 0:
                raise CapabilityUnavailableError(
                    "Native services require their installed Linux Root controller"
                )
            if args.action != "review" and not args.confirm:
                raise InvalidInputError(
                    "Installing or starting native services requires explicit confirmation"
                )
            selected = native_remote_services.load(args.profile, args.profile_sha256)
            native_remote_services.checked_installation(selected)
            if args.action == "review":
                result = {
                    "profile": native_remote_services.PROFILE,
                    "state": "reviewed",
                    "nodeId": selected["node_id"],
                    "workspaceId": selected["workspace_id"],
                    "prepareReceiptSha256": selected["prepare_receipt_sha256"],
                    "identitiesCreated": False,
                    "keystoreUnlocked": False,
                    "units": [
                        {"name": name, "sha256": hashlib.sha256(raw).hexdigest()}
                        for name, raw in native_remote_services.units(selected).items()
                    ],
                }
            elif args.action == "install":
                native_remote_services.install(selected)
                result = {
                    "state": "services_installed",
                    "identitiesCreated": False,
                    "keystoreUnlocked": False,
                }
            else:
                result = native_remote_services.activate(selected)
        elif args.command in {"bind-ssh", "inspect-ssh"}:
            from potbot.credentials import CredentialStore, credential_profile
            from potbot.dependencies import project_root
            from potbot.domain.remote_provisioning import document, registration, review
            from potbot.tools.remote_ssh import OpenSSH, bind_identity

            with args.input.open("rb") as source:
                selected = document(source.read(65537), 65536)
            if set(selected) == {"node", "project_root"}:
                review(
                    {
                        "requestId": str(UUID(int=1)),
                        "action": "inspect",
                        "confirm": True,
                        "input": selected,
                    }
                )
            else:
                selected = plan_from_value(selected)["manifest"]
            node = registration(selected["node"])
            store = CredentialStore(args.credential_profile or credential_profile())
            if args.command == "bind-ssh":
                bind_identity(
                    store,
                    node,
                    "agent" if args.agent_public_key else "file",
                    args.agent_public_key or args.identity_file,
                )
                result = {
                    "nodeId": str(node.id),
                    "credentialReference": node.credential_reference,
                    "saved": True,
                    "storage": "native_os_credential_vault",
                    "privateKeyCopied": False,
                }
            else:
                result = OpenSSH(store, project_root() / ".potbot/remote-provisioning/ssh").inspect(
                    node, selected["project_root"]
                )
        elif args.command == "apply-revocation":
            from potbot.controller.swarm_requests import apply_revocation
            from potbot.credentials import resolve_postgres_dsn
            from potbot.persistence.database import admin_connection

            with admin_connection(resolve_postgres_dsn("admin"), args.schema) as connection:
                result = apply_revocation(
                    connection,
                    workspace_id=args.workspace_id,
                    owner_principal_id=args.owner_principal_id,
                    request_id=args.request_id,
                )
        elif args.command == "inventory":
            from potbot.tools.local_inventory import InventoryProfile, inspect_local

            result = inspect_local(
                InventoryProfile.read(args.profile, args.workspace_id), args.kind
            )
        else:
            result = (
                observation_receipt() if args.command == "probe" else plan_from_file(args.input)
            )
        print(json.dumps({"result": result}, sort_keys=True, allow_nan=False))
        return 0
    except DomainError as error:
        print(json.dumps({"error": error.to_dict()}, sort_keys=True))
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, RecursionError):
        print(
            json.dumps(
                {
                    "error": {
                        "code": "invalid_input",
                        "message": "The public provisioning input is invalid or unavailable.",
                    }
                },
                sort_keys=True,
            )
        )
    except Exception:
        # Native DB/credential libraries may carry private connection diagnostics.
        print(
            json.dumps(
                {
                    "error": {
                        "code": "capability_unavailable",
                        "message": "Native operator action unavailable; no success confirmed.",
                    }
                }
            )
        )
    return 1
