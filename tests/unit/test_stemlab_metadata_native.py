"""Sealed metadata-only admission; native image evidence is a separate gate."""

from copy import deepcopy
from dataclasses import replace
from uuid import uuid4

import pytest

from potbot.cogs.contracts import TypedCogValue
from potbot.cogs.registry import BoundCogRegistry
from potbot.controller.native_cog_dispatch import installed_cog_operations
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.sandbox_image_selection import ImageSelection
from potbot.tools.execution_contracts import ExecutionPolicy
from potbot.tools.operator_cli import OperatorPaths
from potbot.tools.semantic_contracts import ToolSemanticCatalog
from potbot.tools.stemlab_metadata_cog import install_metadata, require_metadata
from potbot.tools.stemlab_metadata_worker import (
    EXECUTABLE,
    OPERATION,
    REQUEST,
    RESULT,
    validate_request,
)


@pytest.fixture
def installed(tmp_path):
    paths = OperatorPaths(
        workspace_id=uuid4(),
        image_digest="a" * 64,
        qualification_sha256="b" * 64,
        rootfs=tmp_path / "rootfs",
        home=tmp_path / "home",
        model_staging=tmp_path / "stage",
        shared_models=tmp_path / "models",
        shared_tools=tmp_path / "tools",
        ai_config_dir=tmp_path / "ai",
        ai_history_dir=tmp_path / "history",
        controller_ledger=tmp_path / "ledger",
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
                "repository_digest": "c" * 64,
                "max_wall_ms": 60000,
            }
        ],
    }
    return paths, profile


def test_native_binding_is_exact_read_only(installed):
    paths, profile = installed
    (operation,) = installed_cog_operations(profile, "f" * 64, paths)
    assert operation == install_metadata(
        "d" * 64,
        ExecutionPolicy("f" * 64, "b" * 64, "c" * 64, "hosted-native-cog/3", max_wall_ms=60000),
    )
    assert operation.binding.effect_class == "read_only" and operation.argv == (EXECUTABLE,)
    require_metadata(operation)
    with pytest.raises(ScopeDeniedError):
        require_metadata(
            replace(
                operation, binding=replace(operation.binding, effect_class="non_idempotent_write")
            )
        )


@pytest.mark.parametrize(
    "field", ["operation_ref", "entrypoint", "input_type_ref", "output_type_ref"]
)
def test_borrowed_metadata_port_rejected(installed, field):
    paths, p = installed
    p = deepcopy(p)
    value = (
        "/usr/local/tools/other/environment/bin/tool"
        if field == "entrypoint"
        else "syn://type/unrelated-v1"
    )
    p["operations"][0][field] = value
    if field == "entrypoint":
        paths = replace(paths, tool_entrypoints=(*paths.tool_entrypoints, (value, "e" * 64)))
    with pytest.raises(ScopeDeniedError):
        installed_cog_operations(p, "f" * 64, paths)


@pytest.mark.parametrize(
    "value",
    [
        {"path": "../source.wav", "source_sha256": "a" * 64},
        {"path": "source.wav", "source_sha256": "a" * 64, "allow_downloads": True},
        {"path": "source.wav", "source_sha256": "a" * 64, "profile": "pitch"},
        {"path": "source.wav", "source_sha256": "b"},
        {"path": "C:/source.wav", "source_sha256": "a" * 64},
    ],
)
def test_metadata_request_rejects_extra_authority(value):
    with pytest.raises(ValueError):
        validate_request(value)


def test_new_catalogue_does_not_change_legacy_profile():
    legacy = BoundCogRegistry.provenance(stemlab=True)
    metadata = BoundCogRegistry.provenance(stemlab_metadata=True)
    assert legacy.snapshot.fingerprint != metadata.snapshot.fingerprint
    catalog = ToolSemanticCatalog(metadata.snapshot)
    valid = {"path": "media/source.wav", "source_sha256": "a" * 64}
    catalog.validate(TypedCogValue(REQUEST, valid))
    with pytest.raises(InvalidInputError):
        catalog.validate(TypedCogValue(REQUEST, {**valid, "profile": "pitch"}))
    with pytest.raises(ScopeDeniedError):
        BoundCogRegistry.provenance(stemlab=True, stemlab_metadata=True)


def test_metadata_image_requires_exact_digest_and_no_model_override(tmp_path):
    image = ImageSelection("stemlab-metadata-v1", "a" * 40, "b" * 64)
    assert image.signer.endswith("stemlab-metadata-image.yml@refs/heads/main")
    with pytest.raises(InvalidInputError):
        ImageSelection("stemlab-metadata-v1", "a" * 40)
    with pytest.raises(InvalidInputError):
        ImageSelection("stemlab-metadata-v1", "a" * 40, "b" * 64, tmp_path / "models")
