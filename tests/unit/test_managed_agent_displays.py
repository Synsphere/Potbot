import os
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from potbot.tools.managed_agent_displays import managed_agent_context, managed_agent_display_spec

from potbot.context import operator_bootstrap
from potbot.domain.errors import ScopeDeniedError
from potbot.persistence import database


def test_managed_context_exact_scope(monkeypatch):
    workspace, principal = uuid4(), uuid4()
    paths = SimpleNamespace(workspace_id=workspace)
    monkeypatch.setattr(
        operator_bootstrap, "_managed_context_scope", lambda p, s: (workspace, principal, "potbot")
    )

    class DB:
        def __init__(self, dsn, schema):
            assert dsn == "fixture" and schema == "potbot"

        @contextmanager
        def transaction(self, actor):
            assert actor.workspace_id == workspace and actor.principal_id == principal
            yield SimpleNamespace(
                execute=lambda query, params: SimpleNamespace(fetchone=lambda: {"name": "Potbot"})
            )

    monkeypatch.setattr(database, "Database", DB)
    env = {
        "POTBOT_OPERATOR_REQUIRED": "1",
        "POTBOT_DSN": "fixture",
        "POTBOT_OPERATOR_CONTEXT_CONFIG": "scope",
    }
    actor, _, name = managed_agent_context(paths, principal, env)
    assert actor.principal_id == principal and name == "Potbot"
    with pytest.raises(ScopeDeniedError):
        managed_agent_context(paths, uuid4(), env)
    with pytest.raises(ScopeDeniedError):
        managed_agent_context(paths, principal, {**env, "POTBOT_OPERATOR_REQUIRED": "0"})


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory ownership")
def test_private_display_root_is_owner_only(tmp_path):
    tmp_path.chmod(0o700)
    result = managed_agent_display_spec(tmp_path, "Potbot")
    root = tmp_path / "agent-displays"
    assert result == {"root": str(root), "workspaceName": "Potbot", "maxDisplays": 4}
    assert root.stat().st_mode & 0o777 == 0o700
    root.chmod(0o755)
    with pytest.raises(ScopeDeniedError):
        managed_agent_display_spec(tmp_path, "Potbot")
