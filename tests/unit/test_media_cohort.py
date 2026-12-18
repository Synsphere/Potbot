from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from potbot.cogs.contracts import TypedCogValue
from potbot.cogs.execution import execution_cog_snapshot
from potbot.cogs.registry import BoundCogRegistry
from potbot.controller.execution_cogs import ExecutionCogRuntime
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.serialization import canonical_json
from potbot.sandbox_image_selection import ImageSelection
from potbot.tools import pixelcue_worker, rastermoves_worker, stemlab_worker
from potbot.tools.execution_contracts import ExecutionPolicy
from potbot.tools.model_cache_routes import validate_model_destination
from potbot.tools.pixelcue_cog import install_pixelcue
from potbot.tools.rastermoves_cog import install_rastermoves
from potbot.tools.rastermoves_worker import OPERATION, REQUEST, RESULT
from potbot.tools.sandbox_cog_worker import SandboxedCogExecutor
from potbot.tools.stemlab_cog import install_stemlab


def test_closed_media_catalogue_contains_all_three_ports():
    registry = BoundCogRegistry.provenance(media_tools=True)
    assert registry.media_tools_profile
    refs = {str(row.ref) for row in registry.snapshot.types}
    for worker in (pixelcue_worker, stemlab_worker, rastermoves_worker):
        assert {worker.REQUEST, worker.RESULT} <= refs
    with pytest.raises(ScopeDeniedError):
        BoundCogRegistry.provenance(media_tools=True, rest_read=True)
    with pytest.raises(ScopeDeniedError):
        BoundCogRegistry.provenance(media_tools=True, pixelcue=True)


def test_media_image_requires_pinned_digest_and_fixed_signer():
    selection = ImageSelection("media-v1", "a" * 40, "b" * 64)
    assert selection.signer.endswith("media-worker-image.yml@refs/heads/main")
    with pytest.raises(InvalidInputError):
        ImageSelection("media-v1", "a" * 40)
    with pytest.raises(InvalidInputError):
        ImageSelection("media-v1", "a" * 40, "b" * 64, Path("/outside/models"))


def test_native_loader_selects_canonical_writable_cache_for_the_bundle(tmp_path):
    from potbot.controller.native_cog_dispatch import installed_cog_operations
    from potbot.tools.operator_cli import OperatorPaths

    workers = (pixelcue_worker, stemlab_worker, rastermoves_worker)
    paths = OperatorPaths(
        workspace_id=UUID(int=1),
        image_digest="a" * 64,
        qualification_sha256="b" * 64,
        rootfs=tmp_path / "rootfs",
        home=tmp_path / "home",
        model_staging=tmp_path / "model-staging",
        shared_models=tmp_path / "models",
        shared_tools=tmp_path / "tools",
        ai_config_dir=tmp_path / "ai",
        ai_history_dir=tmp_path / "history",
        controller_ledger=tmp_path / "private/ledger.sqlite",
        tool_entrypoints=tuple((worker.EXECUTABLE, "d" * 64) for worker in workers),
    )
    profile = {
        "profile": "potbot.hosted-native-cog/3",
        "workspace_id": str(paths.workspace_id),
        "image_digest": paths.image_digest,
        "qualification_sha256": paths.qualification_sha256,
        "operations": [
            {
                "operation_ref": worker.OPERATION,
                "entrypoint": worker.EXECUTABLE,
                "input_type_ref": worker.REQUEST,
                "output_type_ref": worker.RESULT,
                "repository_digest": "e" * 64,
                "max_wall_ms": 60000,
            }
            for worker in workers
        ],
    }
    operations = installed_cog_operations(profile, "f" * 64, paths)
    assert len(operations) == 3
    for operation, tool in zip(operations, ("pixelcue", "stemlab", "rastermoves"), strict=True):
        assert operation.argv[1] == f"/var/ai/models/{tool}"
        assert validate_model_destination(operation.argv[1]) == operation.argv[1]
        assert operation.binding.effect_class == "non_idempotent_write"


def test_controller_selects_the_three_tool_cohort(monkeypatch):
    from potbot.semantics.ember_service import EmberContractService
    from potbot.semantics.service import SynService
    from potbot.tools.repository import RepositoryStateStore

    policy = ExecutionPolicy("a" * 64, "b" * 64, "c" * 64, "fixture-v1")
    operation = install_rastermoves("d" * 64, policy)
    operations = (operation, install_pixelcue("d" * 64, policy), install_stemlab("d" * 64, policy))
    snapshot = execution_cog_snapshot(media_tools=True)
    actor = WorkspaceContext(uuid4(), uuid4())
    calls, bundles = [], []

    class Database:
        @contextmanager
        def transaction(self, selected):
            assert selected == actor
            yield None

    database = Database()
    artifacts = SimpleNamespace(
        read=lambda *_: canonical_json({"source": snapshot.to_dict()}).encode()
    )
    monkeypatch.setattr(
        SynService,
        "_snapshot",
        staticmethod(
            lambda *_: {
                "artifact_id": uuid4(),
                "source_hash": snapshot.fingerprint,
                "namespace": "fixture",
            }
        ),
    )
    monkeypatch.setattr(
        RepositoryStateStore, "get", lambda *_: {"content_digest": policy.source_digest}
    )
    monkeypatch.setattr(
        EmberContractService,
        "import_bundle",
        lambda _self, _actor, _snapshot, bundle: bundles.append(bundle),
    )
    monkeypatch.setattr(
        SandboxedCogExecutor, "bind_context", lambda _self, *args: calls.append(args)
    )
    executor = object.__new__(SandboxedCogExecutor)
    runtime = ExecutionCogRuntime(
        database=database,
        artifacts=artifacts,
        actor=actor,
        snapshot_id=uuid4(),
        task_revision_id=uuid4(),
        repository_state_id=uuid4(),
        emitter_run_id=uuid4(),
        policy=policy,
        operations=operations,
        admit=lambda *_: None,
        sandbox_executor=executor,
        sandbox_agent_id=uuid4(),
    )
    assert runtime.registry.media_tools_profile is True
    assert runtime.registry.snapshot.fingerprint == snapshot.fingerprint
    assert runtime.operations[("tool", OPERATION)] == operation
    assert len(runtime.catalog.schema_hash(REQUEST)) == 64
    assert len(runtime.catalog.schema_hash(RESULT)) == 64
    runtime.catalog.validate(TypedCogValue(REQUEST, {"action": "models"}))
    assert calls == [(database, actor, operations)]
    assert len(bundles) == 1
    with pytest.raises(InvalidInputError, match="confined analysis scope"):
        runtime.catalog.validate(
            TypedCogValue(
                REQUEST,
                {
                    "action": "upscale_image",
                    "path": "../private.png",
                    "output": "out.png",
                    "model": "example",
                },
            )
        )
