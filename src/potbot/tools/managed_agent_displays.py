"""Admission of private agent displays in the managed WSL core."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError


def managed_agent_context(paths, principal: UUID, env: dict[str, str]):
    """Resolve only the already authenticated operator scope and database."""
    from potbot.context.operator_bootstrap import _managed_context_scope
    from potbot.persistence.database import Database

    if env.get("POTBOT_OPERATOR_REQUIRED") != "1":
        raise ScopeDeniedError("managed operator scope required")
    workspace, owner, schema = _managed_context_scope(
        paths, env.get("POTBOT_OPERATOR_CONTEXT_CONFIG", "")
    )
    if workspace != paths.workspace_id or owner != principal:
        raise ScopeDeniedError("managed operator identity mismatch")
    dsn = env.get("POTBOT_DSN")
    if not dsn:
        raise ScopeDeniedError("managed operator database unavailable")
    actor = WorkspaceContext(workspace, owner)
    database = Database(dsn, schema)
    with database.transaction(actor) as connection:
        row = connection.execute("SELECT name FROM workspaces WHERE id=%s", (workspace,)).fetchone()
    if row is None or not isinstance(row["name"], str) or not 1 <= len(row["name"]) <= 80:
        raise ScopeDeniedError("workspace name unavailable")
    return actor, database, row["name"]


def managed_agent_display_spec(private: Path, workspace_name: str) -> dict:
    root = private / "agent-displays"
    if (
        not private.is_absolute()
        or private.is_symlink()
        or private.stat().st_uid != os.getuid()
        or private.stat().st_mode & 0o077
    ):
        raise ScopeDeniedError("managed agent display parent is not private")
    root.mkdir(mode=0o700, exist_ok=True)
    info = root.lstat()
    if (
        root.is_symlink()
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise ScopeDeniedError("managed agent display root is not private")
    return {"root": str(root), "workspaceName": workspace_name, "maxDisplays": 4}


def enroll_live_test_agent(apps, agent: UUID, request: UUID):
    """Trusted setup only; deterministic fresh identity, real registered home."""
    from potbot.context.agent import AgentContextLifecycle, ContextIdentity
    from potbot.context.service import WorkspaceContextService

    if os.environ.get("POTBOT_MANAGED_WSL_XPRA") != "1" or apps.agent_displays is None:
        raise ScopeDeniedError("test agent enrollment requires managed Xpra")
    registry = apps.agent_displays.homes
    paths = SimpleNamespace(workspace_id=apps.workspace_id, controller_ledger=registry.ledger.path)
    actor, db, name = managed_agent_context(paths, apps.principal_id, dict(os.environ))
    if name != registry.workspace_name or registry.lookup(apps.workspace_id, agent) is not None:
        raise ScopeDeniedError("test agent identity is not fresh for this workspace")
    lifecycle = AgentContextLifecycle(WorkspaceContextService(db), registry)
    return lifecycle.provision(
        ContextIdentity(actor, agent), idempotency_key="private-signin-test-" + request.hex
    )
