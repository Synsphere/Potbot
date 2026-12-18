"""The ordinary native job loader must preserve the sealed RasterMoves contract."""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from uuid import uuid4

import pytest

from potbot.controller.native_cog_dispatch import installed_cog_operations
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.tools.execution_contracts import ExecutionPolicy
from potbot.tools.operator_cli import OperatorPaths, parse_manifest
from potbot.tools.rastermoves_cog import install_rastermoves, require_rastermoves
from potbot.tools.rastermoves_worker import EXECUTABLE, OPERATION, REQUEST, RESULT


@pytest.fixture
def installation(tmp_path):
    paths = OperatorPaths(
        workspace_id=uuid4(),
        image_digest="a" * 64,
        qualification_sha256="b" * 64,
        rootfs=tmp_path / "rootfs",
        home=tmp_path / "home",
        model_staging=tmp_path / "staging",
        shared_models=tmp_path / "models",
        shared_tools=tmp_path / "tools",
        ai_config_dir=tmp_path / "ai",
        ai_history_dir=tmp_path / "history",
        controller_ledger=tmp_path / "private" / "ledger.sqlite",
        tool_entrypoints=((EXECUTABLE, "d" * 64),),
    )
    profile = {
        "profile": "potbot.hosted-native-cog/3",
        "workspace_id": str(paths.workspace_id),
        "image_digest": paths.image_digest,
        "qualification_sha256": paths.qualification_sha256,
        "operations": [
            {
                "operation_ref": OPERATION,
                "entrypoint": EXECUTABLE,
                "input_type_ref": REQUEST,
                "output_type_ref": RESULT,
                "repository_digest": "e" * 64,
                "max_wall_ms": 60_000,
            }
        ],
    }
    return paths, profile


def test_native_job_loader_preserves_rastermoves_typed_json_and_model_mount(installation):
    paths, profile = installation
    (operation,) = installed_cog_operations(profile, "f" * 64, paths)
    expected = install_rastermoves(
        "d" * 64,
        ExecutionPolicy(
            "f" * 64,
            paths.qualification_sha256,
            "e" * 64,
            "hosted-native-cog/3",
            max_wall_ms=60_000,
        ),
    )
    require_rastermoves(operation)
    assert operation == expected
    assert operation.argv == (EXECUTABLE, "/models/rastermoves")
    assert operation.protocol == "typed-json/v1"


@pytest.mark.parametrize(
    "change",
    [
        {"operation_ref": "syn://thing/unrelated-tool-v1"},
        {"entrypoint": "/usr/local/tools/other/environment/bin/analyse"},
        {"input_type_ref": "syn://type/unrelated-request-v1"},
        {"output_type_ref": "syn://type/unrelated-result-v1"},
        {"model_deployment": {"deployment": {}, "engine_sha256": "1" * 64}},
    ],
)
def test_rastermoves_worker_and_ports_cannot_be_borrowed(installation, change):
    paths, original = installation
    profile = deepcopy(original)
    profile["operations"][0].update(change)
    other = "/usr/local/tools/other/environment/bin/analyse"
    if change.get("entrypoint") == other:
        from dataclasses import replace

        paths = replace(paths, tool_entrypoints=(*paths.tool_entrypoints, (other, "2" * 64)))
    with pytest.raises(ScopeDeniedError):
        installed_cog_operations(profile, "f" * 64, paths)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX owner/mode admission")
@pytest.mark.parametrize(
    "entrypoint,accepted",
    [
        (EXECUTABLE, True),
        (EXECUTABLE + "-other", False),
        ("/usr/local/libexec/arbitrary-tool", False),
    ],
)
def test_operator_manifest_admits_only_the_fixed_rastermoves_image_worker(
    installation, tmp_path, entrypoint, accepted
):
    paths, _ = installation
    payload = {
        "workspace_id": str(paths.workspace_id),
        "image_digest": paths.image_digest,
        "qualification_sha256": paths.qualification_sha256,
        "tool_entrypoints": {entrypoint: "d" * 64},
    }
    for name in [
        "rootfs",
        "home",
        "model_staging",
        "shared_models",
        "shared_tools",
        "ai_config_dir",
        "ai_history_dir",
        "controller_ledger",
    ]:
        target = tmp_path / name
        if name == "controller_ledger":
            target.touch()
        else:
            target.mkdir()
        payload[name] = str(target)
    manifest = tmp_path / "operator.json"
    manifest.write_text(json.dumps(payload))
    manifest.chmod(0o600)
    if accepted:
        assert dict(parse_manifest(manifest).tool_entrypoints) == {EXECUTABLE: "d" * 64}
    else:
        with pytest.raises(InvalidInputError):
            parse_manifest(manifest)
