"""A worst-case metadata response must still fit the existing native HTTP client."""

from __future__ import annotations

import copy
import hashlib
import json
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.controller import settings
from potbot.desktop_settings_client import MAX_RESPONSE, project_document
from potbot.tools.local_inventory import InventoryProfile, inspect_local


@pytest.mark.parametrize("kind", ["models", "tools"])
def test_large_metadata_is_a_bounded_subset_that_the_native_client_accepts(
    tmp_path, monkeypatch, kind
):
    (tmp_path / "models").mkdir()
    (tmp_path / "models/a.safetensors").write_bytes(b"fixture")
    package = tmp_path / "packages/fixture.dist-info"
    package.mkdir(parents=True)
    (package / "METADATA").write_text("Name: fixture\nVersion: 1\n\n")
    context = SimpleNamespace(workspace_id=uuid4(), principal_id=uuid4())
    profile = InventoryProfile(
        context.workspace_id, tmp_path, "Bounded fixture", ("models",), ("packages",)
    )
    observed = inspect_local(profile, kind)
    prototype = observed["items"][0]
    if kind == "models":
        prototype["metadata"]["architectures"] = [f"Model{i}" + "x" * 94 for i in range(8)]
        prototype["metadata"]["fileSet"].update(
            indexStatus="observed",
            status="incomplete",
            expectedFiles=256,
            presentFiles=0,
            missingFiles=[f"missing{i:02}" + "x" * 175 + ".safetensors" for i in range(16)],
            missingFilesTruncated=True,
        )
    else:
        prototype["metadata"]["dependencyNames"] = [f"dep{i:02}" + "x" * 95 for i in range(32)]
        prototype["metadata"]["consoleScripts"] = [f"cli{i:02}" + "x" * 74 for i in range(24)]
        prototype["metadata"]["guiScripts"] = [f"gui{i:02}" + "x" * 74 for i in range(24)]
    observed["items"] = []
    for i in range(100):
        row = copy.deepcopy(prototype)
        row["id"] = "local:" + hashlib.sha256(str(i).encode()).hexdigest()
        observed["items"].append(row)

    class Connection:
        def execute(self, *_args):
            return self

        def fetchall(self):
            return []

    database = SimpleNamespace(transaction=lambda _context: nullcontext(Connection()))
    monkeypatch.setattr(settings, "inspect_local", lambda *_args: copy.deepcopy(observed))
    result = settings.SettingsService(database).inventory_view(context, kind)
    raw = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()
    assert len(raw) < MAX_RESPONSE
    assert 0 < len(result["items"]) < 100
    assert result["recordsTruncated"] and result["local"]["truncated"]
    assert result["local"]["status"] == "partial"
    assert (
        project_document(kind, json.loads(raw), str(context.workspace_id))["items"]
        == result["items"]
    )


def test_a_metadata_file_growing_before_open_cannot_exceed_the_shared_read_budget(
    tmp_path, monkeypatch
):
    import os
    import time
    from pathlib import Path

    from potbot.tools.inventory_details import MetadataInspection

    target = tmp_path / "config.json"
    target.write_bytes(b"")
    reader = MetadataInspection(tmp_path, time.monotonic() + 5)
    reader.remaining_bytes = 4
    original = os.open

    def growing(path, *args, **kwargs):
        if Path(path) == target:
            target.write_bytes(b'{"model_type":"fixture"}')
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", growing)
    state, raw = reader._read(target, 65536)
    assert state == "limited" and reader.limited
    assert len(raw) <= 4 and reader.remaining_bytes >= 0
