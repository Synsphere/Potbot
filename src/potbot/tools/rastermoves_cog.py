"""Sealed optional RasterMoves ports and installation for the native tool Cog."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

from potbot.domain.errors import ScopeDeniedError
from potbot.domain.serialization import content_hash
from potbot.tools.execution_contracts import ExecutionPolicy, WorkBinding, digest
from potbot.tools.rastermoves_worker import ACTIONS, EXECUTABLE, OPERATION, REQUEST, RESULT
from potbot.tools.sandbox_cog_worker import SandboxedCogOperation


def schemas() -> dict[str, dict[str, Any]]:
    from potbot.tools.semantic_contracts import HASH, obj

    path = {"type": "string", "minLength": 1, "maxLength": 512}
    catalogue = obj(
        {
            "action": {"const": "models"},
            "query": {"type": "string", "maxLength": 120},
            "allow_downloads": {"type": "boolean", "default": True},
        },
        optional=("query", "allow_downloads"),
    )
    upscale = obj(
        {
            "action": {"enum": list(ACTIONS[1:])},
            "path": path,
            "output": path,
            "model": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"},
            "scale": {"type": "integer", "minimum": 1, "maximum": 4},
            "tile": {"type": "integer", "minimum": 64, "maximum": 512},
            "device": {"enum": ["auto", "cpu", "cuda"]},
            "alpha": {"enum": ["lanczos", "model"]},
            "allow_downloads": {"type": "boolean", "default": True},
        },
        optional=("scale", "tile", "device", "alpha", "allow_downloads"),
    )
    return {
        REQUEST: {"oneOf": [catalogue, upscale]},
        RESULT: obj(
            {
                "schema": {"const": "potbot.rastermoves/1"},
                "rastermoves_version": {"type": "string", "maxLength": 64},
                "action": {"enum": list(ACTIONS)},
                "source": {"anyOf": [{"type": "null"}, obj({"path": path, "sha256": HASH})]},
                "output": {
                    "anyOf": [
                        {"type": "null"},
                        obj({"path": path, "sha256": HASH, "report_path": path}),
                    ]
                },
                "models": {
                    "type": "array",
                    "maxItems": 20,
                    "items": obj(
                        {
                            "id": {"type": "string", "maxLength": 128},
                            "name": {"type": "string", "maxLength": 160},
                            "scale": {"type": "integer", "minimum": 1, "maximum": 64},
                            "license": {"type": "string", "maxLength": 256},
                        }
                    ),
                },
                "models_truncated": {"type": "boolean"},
                "report": {"type": "object"},
            }
        ),
    }


def install_rastermoves(
    executable_sha256: str, policy: ExecutionPolicy, *, models_dir: str = "/models/rastermoves"
) -> SandboxedCogOperation:
    mount = PurePosixPath(models_dir)
    if (
        not (mount.is_relative_to("/models") or mount.is_relative_to("/var/ai/models"))
        or ".." in mount.parts
        or str(mount) != models_dir
        or any(ord(c) < 32 for c in models_dir)
    ):
        raise ScopeDeniedError("RasterMoves needs an exact operator-installed model mount")
    if policy.max_output_bytes < 16_384:
        raise ScopeDeniedError("RasterMoves needs the standard 16 KiB typed output allowance")
    argv = (EXECUTABLE, models_dir)
    checksum = digest(executable_sha256)
    return SandboxedCogOperation(
        WorkBinding(
            "tool",
            OPERATION,
            REQUEST,
            RESULT,
            content_hash({"argv": argv, "executable_sha256": checksum}),
            "non_idempotent_write",
            policy,
        ),
        argv,
        checksum,
    )


def require_rastermoves(operation: SandboxedCogOperation) -> None:
    if len(operation.argv) != 2 or operation != install_rastermoves(
        operation.executable_sha256,
        operation.binding.policy,
        models_dir=operation.argv[1],
    ):
        raise ScopeDeniedError("RasterMoves requires its exact installed worker binding")
