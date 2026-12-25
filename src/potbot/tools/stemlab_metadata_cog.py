"""Fixed read-only StemLab metadata operation; distinct from analysis/cache operations."""

from __future__ import annotations

from typing import Any

from potbot.domain.errors import ScopeDeniedError
from potbot.domain.serialization import content_hash
from potbot.tools.execution_contracts import ExecutionPolicy, WorkBinding, digest
from potbot.tools.sandbox_cog_worker import SandboxedCogOperation
from potbot.tools.stemlab_metadata_worker import EXECUTABLE, OPERATION, REQUEST, RESULT


def schemas() -> dict[str, dict[str, Any]]:
    from potbot.tools.semantic_contracts import HASH, obj

    return {
        REQUEST: obj(
            {"path": {"type": "string", "minLength": 1, "maxLength": 512}, "source_sha256": HASH}
        ),
        RESULT: obj(
            {
                "schema": {"const": "potbot.stemlab-metadata/1"},
                "stemlab_version": {"type": "string", "maxLength": 64},
                "source_sha256": HASH,
                "audio": {"type": "object"},
            }
        ),
    }


def install_metadata(executable_sha256: str, policy: ExecutionPolicy) -> SandboxedCogOperation:
    if policy.max_output_bytes < 16_384:
        raise ScopeDeniedError("StemLab metadata needs the standard typed output allowance")
    checksum = digest(executable_sha256)
    argv = (EXECUTABLE,)
    return SandboxedCogOperation(
        WorkBinding(
            "tool",
            OPERATION,
            REQUEST,
            RESULT,
            content_hash({"argv": argv, "executable_sha256": checksum}),
            "read_only",
            policy,
        ),
        argv,
        checksum,
    )


def require_metadata(operation: SandboxedCogOperation) -> None:
    if operation != install_metadata(operation.executable_sha256, operation.binding.policy):
        raise ScopeDeniedError("StemLab metadata requires its exact read-only worker binding")
