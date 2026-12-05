"""Native operator selection of the managed API's bounded inventory profile.

This is local service configuration, never an HTTP filesystem API. Existing
inventory routes continue to scan only their selected project-relative roots.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID

from potbot.credentials import credential_profile
from potbot.domain.errors import InvalidInputError, RevisionConflictError, ScopeDeniedError
from potbot.tools.local_inventory import InventoryProfile


def _snapshot(workspace_id: str, principal_id: str, base: str) -> tuple[Any, str]:
    from potbot.service import _configuration_snapshot

    config, fingerprint = _configuration_snapshot()
    host = "[" + config.host + "]" if ":" in config.host else config.host
    if (
        config.workspace_id != workspace_id
        or config.principal_id != principal_id
        or config.credential_profile != credential_profile()
        or base != f"http://{host}:{config.port}"
    ):
        raise ScopeDeniedError("Inventory setup requires this installation's native Home scope")
    return config, fingerprint


def current(workspace_id: str, principal_id: str, base: str) -> dict[str, Any]:
    config, fingerprint = _snapshot(workspace_id, principal_id, base)
    return {"profile": config.inventory_profile, "configSha256": fingerprint}


def review(
    workspace_id: str, principal_id: str, base: str, profile_path: Path | None
) -> dict[str, Any]:
    """Review bounded configuration only; do not scan roots or load packages."""
    _, fingerprint = _snapshot(workspace_id, principal_id, base)
    selected = None
    profile = None
    if profile_path is not None:
        try:
            if not profile_path.is_absolute():
                raise ValueError
            selected = profile_path.resolve(strict=True)
            profile = InventoryProfile.read(selected, UUID(workspace_id))
        except (OSError, ValueError):
            raise InvalidInputError("Select an available absolute inventory profile file") from None
    return {
        "schema": "potbot-service-inventory-selection/v1",
        "workspaceId": workspace_id,
        "principalId": principal_id,
        "base": base,
        "configSha256": fingerprint,
        "profile": str(selected) if selected is not None else None,
        "profileSha256": profile.fingerprint if profile is not None else None,
        "projectRoot": str(profile.project_root) if profile is not None else None,
        "nodeLabel": profile.node_label if profile is not None else None,
        "modelRoots": list(profile.model_roots) if profile is not None else [],
        "toolRoots": list(profile.tool_roots) if profile is not None else [],
        "apply": "next_service_start",
    }


def apply(
    workspace_id: str, principal_id: str, base: str, selection: dict[str, Any]
) -> dict[str, Any]:
    from potbot.service import _atomic_configuration

    config, fingerprint = _snapshot(workspace_id, principal_id, base)
    if not isinstance(selection, dict) or selection.get("configSha256") != fingerprint:
        raise RevisionConflictError("Service configuration changed; review the selection again")
    selected = selection.get("profile")
    if selected is not None and not isinstance(selected, str):
        raise InvalidInputError("Inventory selection is invalid")
    checked = review(
        workspace_id, principal_id, base, Path(selected) if selected is not None else None
    )
    if checked != selection:
        raise RevisionConflictError("Inventory profile changed; review the selection again")
    changed = config.inventory_profile != checked["profile"]
    if changed:
        _atomic_configuration(
            replace(config, inventory_profile=checked["profile"]), expected_sha256=fingerprint
        )
    return {
        "inventory_profile_configured": checked["profile"] is not None,
        "profile_sha256": checked["profileSha256"],
        "changed": changed,
        "applies_on_next_start": True,
        "service_restarted": False,
        "roots_scanned": False,
    }
