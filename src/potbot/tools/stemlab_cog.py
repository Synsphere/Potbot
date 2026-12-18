"""Sealed optional StemLab ports and installation for the native tool Cog."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

from potbot.domain.errors import ScopeDeniedError
from potbot.domain.serialization import content_hash
from potbot.tools.execution_contracts import ExecutionPolicy, WorkBinding, digest
from potbot.tools.sandbox_cog_worker import SandboxedCogOperation
from potbot.tools.stemlab_worker import EXECUTABLE, OPERATION, PROFILES, REQUEST, RESULT


def schemas() -> dict[str, dict[str, Any]]:
    from potbot.tools.semantic_contracts import HASH, obj

    result = {
        REQUEST: obj(
            {
                "path": {"type": "string", "minLength": 1, "maxLength": 512},
                "profile": {"enum": list(PROFILES)},
                "allow_downloads": {"type": "boolean", "default": True},
            }
        ),
        RESULT: obj(
            {
                "schema": {"const": "potbot.stemlab-analysis/1"},
                "stemlab_version": {"type": "string", "maxLength": 64},
                "profile": {"enum": list(PROFILES)},
                "source_sha256": HASH,
                "audio": {"type": "object"},
                "summary": {"type": ["object", "null"]},
                "limits": {"type": "string", "maxLength": 1024},
            }
        ),
    }

    result[REQUEST]["required"] = ["path", "profile"]
    return result


def install_stemlab(
    executable_sha256: str, policy: ExecutionPolicy, *, models_dir: str = "/models/stemlab"
) -> SandboxedCogOperation:
    mount = PurePosixPath(models_dir)
    if (
        not (mount.is_relative_to("/models") or mount.is_relative_to("/var/ai/models"))
        or ".." in mount.parts
        or str(mount) != models_dir
        or any(ord(c) < 32 for c in models_dir)
    ):
        raise ScopeDeniedError("StemLab needs an exact operator-installed model mount")
    if policy.max_output_bytes < 16_384:
        raise ScopeDeniedError("StemLab needs the standard 16 KiB typed output allowance")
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


def require_stemlab(operation: SandboxedCogOperation) -> None:
    if len(operation.argv) != 2 or operation != install_stemlab(
        operation.executable_sha256,
        operation.binding.policy,
        models_dir=operation.argv[1],
    ):
        raise ScopeDeniedError("StemLab requires its exact installed worker binding")
