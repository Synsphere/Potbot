"""Exercise workspace command defaults without a database or identity mutation."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest

from potbot.persistence import admin_cli


@pytest.mark.parametrize("explicit", [None, "Reviewed workspace"])
def test_workspace_create_defaults_to_potbot_and_preserves_explicit_name(
    explicit, monkeypatch, tmp_path, capsys
):
    created = []
    identity = uuid4()

    def provision(dsn, schema, name, *, sandbox_root):
        created.append((dsn, schema, name, sandbox_root))
        return identity

    monkeypatch.setattr(admin_cli, "_environment", lambda _name: "public-fixture-dsn")
    monkeypatch.setattr(admin_cli, "provision_workspace", provision)
    args = ["workspace-create", "--sandbox-root", str(tmp_path)]
    if explicit is not None:
        args.extend(["--name", explicit])
    assert admin_cli.main(args) == 0
    assert created == [("public-fixture-dsn", "potbot", explicit or "Potbot", str(tmp_path))]
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "succeeded"
    assert result["result"]["workspace_id"] == str(identity)
