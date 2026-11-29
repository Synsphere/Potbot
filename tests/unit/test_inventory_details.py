"""Real file observations, strict projections and no-execution metadata boundaries."""

from __future__ import annotations

import copy
import json
import os
import socket
import stat
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.desktop_inventory import details, matches
from potbot.desktop_settings_client import NativeSettingsError, project_document
from potbot.domain.inventory_details import project_metadata
from potbot.tools.inventory_details import MetadataInspection
from potbot.tools.local_inventory import InventoryProfile, inspect_local


def fixture(tmp_path):
    (tmp_path / "models").mkdir()
    (tmp_path / "packages").mkdir()
    return InventoryProfile(uuid4(), tmp_path, "Metadata fixture node", ("models",), ("packages",))


def model(tmp_path):
    (tmp_path / "models/config.json").write_text(
        json.dumps(
            {
                "model_type": "fixture",
                "architectures": ["FixtureForCausalLM"],
                "torch_dtype": "float16",
                "max_position_embeddings": 8192,
                "quantization_config": {"quant_method": "gptq", "bits": 4},
                "private": "DO_NOT_EXPORT",
            }
        )
    )
    (tmp_path / "models/a.safetensors").write_bytes(b"NOT REAL WEIGHTS")
    (tmp_path / "models/model.safetensors.index.json").write_text(
        json.dumps({"weight_map": {"layer.0": "a.safetensors", "layer.1": "b.safetensors"}})
    )


def test_model_metadata_and_missing_shards_never_read_weight_bytes(tmp_path, monkeypatch):
    profile = fixture(tmp_path)
    model(tmp_path)
    opened = []
    original = os.open

    def guarded(path, *args, **kwargs):
        assert Path(path).name in {"config.json", "model.safetensors.index.json"}
        opened.append(Path(path).name)
        return original(path, *args, **kwargs)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Inventory attempted execution or network access")

    monkeypatch.setattr(os, "open", guarded)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    row = inspect_local(profile, "models")["items"][0]
    metadata = row["metadata"]
    assert metadata["modelType"] == "fixture" and metadata["contextTokens"] == 8192
    assert metadata["architectures"] == ["FixtureForCausalLM"]
    assert metadata["dtype"] == "float16" and metadata["quantizationBits"] == 4
    assert metadata["fileSet"]["status"] == "incomplete"
    assert metadata["fileSet"]["missingFiles"] == ["b.safetensors"]
    assert row["presence"] == "observed" and row["qualification"] == "unknown"
    assert row["permission"] == "not_evaluated" and row["verification"] == "not_checked"
    assert "DO_NOT_EXPORT" not in json.dumps(row)
    assert opened == ["config.json", "model.safetensors.index.json"]
    assert "1 of 2" in details(row) and matches(row, "fixtureforcausallm", "incomplete")


def test_shard_set_refresh_complete_unlisted_and_directory_cache(tmp_path, monkeypatch):
    profile = fixture(tmp_path)
    model(tmp_path)
    (tmp_path / "models/b.safetensors").write_bytes(b"fixture")
    (tmp_path / "models/unlisted.safetensors").write_bytes(b"fixture")
    reads = []
    original = os.open

    def track(path, *args, **kwargs):
        reads.append(Path(path).name)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", track)
    rows = inspect_local(profile, "models")["items"]
    assert [r["metadata"]["fileSet"]["status"] for r in rows] == [
        "complete",
        "complete",
        "not_listed",
    ]
    assert len(reads) == 2
    assert rows[2]["metadata"]["fileSet"]["expectedFiles"] is None


@pytest.mark.parametrize(
    "value",
    [
        "../secret.safetensors",
        "/private.safetensors",
        "C:/private.safetensors",
        "other\\private.safetensors",
        "config.json",
        "..",
        "https://private.safetensors",
    ],
)
def test_untrusted_index_cannot_select_other_paths(tmp_path, value):
    profile = fixture(tmp_path)
    model(tmp_path)
    (tmp_path / "models/model.safetensors.index.json").write_text(
        json.dumps({"weight_map": {"x": value}})
    )
    metadata = inspect_local(profile, "models")["items"][0]["metadata"]
    assert metadata["fileSet"]["indexStatus"] == "invalid"
    assert metadata["fileSet"]["status"] == "unknown"
    assert value not in json.dumps(metadata)


@pytest.mark.parametrize(
    "raw",
    [
        '{"model_type":"a","model_type":"b"}',
        '{"max_position_embeddings":NaN}',
        '{"architectures":"PRIVATE"}',
        '{"model_type":"secret://private"}',
        '{"max_position_embeddings":true}',
        '{"quantization_config":[]}',
    ],
)
def test_bad_configuration_is_labelled_without_exporting_raw_content(tmp_path, raw):
    profile = fixture(tmp_path)
    model(tmp_path)
    (tmp_path / "models/config.json").write_text(raw)
    result = inspect_local(profile, "models")
    assert result["items"][0]["metadata"]["configStatus"] == "invalid"
    assert result["items"][0]["metadata"]["modelType"] is None
    assert "PRIVATE" not in json.dumps(result)


def test_missing_and_oversized_sidecars_have_distinct_states(tmp_path):
    profile = fixture(tmp_path)
    (tmp_path / "models/fixture.gguf").write_bytes(b"fixture")
    assert inspect_local(profile, "models")["items"][0]["metadata"]["configStatus"] == "missing"
    (tmp_path / "models/config.json").write_bytes(b" " * 65537)
    assert inspect_local(profile, "models")["items"][0]["metadata"]["configStatus"] == "limited"


def test_budget_exhaustion_never_claims_a_complete_shard_set(tmp_path):
    fixture(tmp_path)
    model(tmp_path)
    reader = MetadataInspection(tmp_path, time.monotonic() + 5)
    reader.remaining_stats = 4  # Config and index each require before/after metadata.
    metadata = reader.model(tmp_path / "models/a.safetensors")
    assert metadata["fileSet"]["indexStatus"] == "limited"
    assert metadata["fileSet"]["status"] == "unknown" and reader.limited


def test_reparse_metadata_is_not_opened(tmp_path, monkeypatch):
    profile = fixture(tmp_path)
    model(tmp_path)
    original = Path.lstat

    def reparse(path, *args, **kwargs):
        if path.name == "config.json":
            return SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0x400)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", reparse)
    assert inspect_local(profile, "models")["items"][0]["metadata"]["configStatus"] == "unavailable"


def test_package_declares_commands_and_dependency_names_without_private_targets(
    tmp_path, monkeypatch
):
    profile = fixture(tmp_path)
    package = tmp_path / "packages/fixture.dist-info"
    package.mkdir()
    (package / "METADATA").write_text(
        'Name: fixture\nVersion: 1.2\nRequires-Python: >=3.12\nRequires-Dist: Some_Dependency>=1; python_version>="3.12"\nRequires-Dist: private-dep @ https://user:PRIVATE@host.invalid/package\nRequires-Dist: Some.Dependency[extra]\n\nPRIVATE BODY'
    )
    (package / "entry_points.txt").write_text(
        "[console_scripts]\nFixtureCLI = private.module:PRIVATE_TARGET\n[gui_scripts]\nfixture-ui = another.module:PRIVATE_GUI\n"
    )
    (package / "direct_url.json").write_text('{"url":"PRIVATE"}')

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Package was executed")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    row = inspect_local(profile, "tools")["items"][0]
    metadata = row["metadata"]
    assert metadata["dependencyNames"] == ["private-dep", "some-dependency"]
    assert metadata["consoleScripts"] == ["FixtureCLI"] and metadata["guiScripts"] == ["fixture-ui"]
    assert metadata["requiresPython"] == ">=3.12"
    assert "PRIVATE" not in json.dumps(row) and str(tmp_path) not in json.dumps(row)
    assert matches(row, "fixturecli", "console") and matches(row, "some-dependency", "gui")
    assert "have not been checked" in details(row)


@pytest.mark.parametrize(
    "text",
    [
        "[console_scripts]\na=m:f\na=n:g\n",
        "[console_scripts]\na=unterminated\n[broken",
        "[DEFAULT]\ninherited=m:f\n[console_scripts]\na=m:f\n",
    ],
)
def test_invalid_entry_points_do_not_create_commands(tmp_path, text):
    profile = fixture(tmp_path)
    package = tmp_path / "packages/a.dist-info"
    package.mkdir()
    (package / "METADATA").write_text("Name: fixture\nVersion: 1\n\n")
    (package / "entry_points.txt").write_text(text)
    metadata = inspect_local(profile, "tools")["items"][0]["metadata"]
    assert metadata["entryPointsStatus"] == "invalid" and metadata["consoleScripts"] == []


def test_projection_refuses_forged_completeness_and_keeps_old_api_documents(tmp_path):
    profile = fixture(tmp_path)
    model(tmp_path)
    row = inspect_local(profile, "models")["items"][0]
    wire = json.loads(
        (Path(__file__).parents[2] / "frontend/tests/fixtures/settings-http.json").read_text()
    )
    value = wire["models"]
    value["items"] = [row]
    projected = project_document("models", value, value["workspaceId"])
    assert projected["items"][0]["metadata"] == row["metadata"]
    corrupt = copy.deepcopy(value)
    corrupt["items"][0]["metadata"]["fileSet"]["status"] = "complete"
    with pytest.raises(NativeSettingsError, match="invalid scoped"):
        project_document("models", corrupt, value["workspaceId"])
    del value["items"][0]["metadata"]
    assert "metadata" not in project_document("models", value, value["workspaceId"])["items"][0]


def test_public_projection_drops_unknown_fields_and_rejects_wrong_kind(tmp_path):
    profile = fixture(tmp_path)
    model(tmp_path)
    metadata = inspect_local(profile, "models")["items"][0]["metadata"]
    metadata["private"] = "PRIVATE"
    assert "PRIVATE" not in json.dumps(project_metadata(metadata, "models"))
    with pytest.raises(ValueError):
        project_metadata(metadata, "tools")


@pytest.mark.parametrize(
    "format_name,index_name,suffix",
    [
        ("safetensors", "model.safetensors.index.json", ".safetensors"),
        ("pytorch_bin", "pytorch_model.bin.index.json", ".bin"),
    ],
)
def test_all_shards_missing_retains_the_index_observation(
    tmp_path, format_name, index_name, suffix
):
    profile = fixture(tmp_path)
    (tmp_path / "models" / index_name).write_text(
        json.dumps({"weight_map": {"x": "missing" + suffix}})
    )
    row = inspect_local(profile, "models")["items"][0]
    assert row["name"] == index_name and "all indexed payloads missing" in row["detail"]
    assert row["metadata"]["format"] == format_name
    assert row["metadata"]["fileSet"]["presentFiles"] == 0
    assert row["metadata"]["fileSet"]["expectedFiles"] == 1
    assert matches(row, "", "incomplete")
