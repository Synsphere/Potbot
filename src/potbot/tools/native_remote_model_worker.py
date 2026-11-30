"""Pinned offline inference in the native workspace account, using existing ports."""

from __future__ import annotations

import argparse
import os
import sys
from functools import partial
from pathlib import Path
from typing import Any

from potbot.controller.model_reasoning_results import deployment_from_content
from potbot.domain.live_controls import digest, identity
from potbot.domain.serialization import canonical_json
from potbot.syn_release.contracts import document, fields
from potbot.tools.native_model_worker import (
    run_inference,
    run_work,
)
from potbot.tools.native_remote_profile import protected_bytes


class NativeModelPorts:
    def __init__(self, work: dict[str, Any]) -> None:
        self.work = work

    def work_input(self) -> dict[str, Any]:
        return self.work

    def finish_work(self, type_ref: str, value: Any, *, request_id: str) -> None:
        identity(request_id)
        raw = canonical_json({"type_ref": type_ref, "value": value}).encode()
        if len(raw) > 16384:
            raise ValueError("Native model result exceeds its declared port bound")
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()


def main(argv: Any = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if sys.platform != "linux" or os.getuid() == 0:
            raise ValueError("Inference requires the selected non-root native workspace account")
        selected = fields(
            document(protected_bytes(args.profile)),
            {
                "profile",
                "workspace_id",
                "owner_uid",
                "project_root",
                "engine_root",
                "engine_library",
                "engine_sha256",
                "models_root",
                "deployment",
                "device",
            },
        )
        identity(selected["workspace_id"])
        digest(selected["engine_sha256"])
        if (
            selected["profile"] != "potbot.native-remote-model/1"
            or type(selected["owner_uid"]) is not int
            or selected["owner_uid"] != os.getuid()
            or selected["device"] != "cpu"
        ):
            raise ValueError(
                "Native inference differs from the installed workspace, account or CPU backend"
            )
        project, models, engine = (
            Path(selected[name]) for name in ("project_root", "models_root", "engine_root")
        )
        library = Path(selected["engine_library"])
        if (
            not project.is_absolute()
            or project.resolve(strict=True) != project
            or project.stat().st_uid != os.getuid()
            or not models.is_relative_to(project / "models")
            or models == project / "models"
            or models.resolve(strict=True) != models
            or models.stat().st_uid != 0
            or models.stat().st_mode & 0o022
            or not engine.is_absolute()
            or engine.resolve(strict=True) != engine
            or library.is_absolute()
            or ".." in library.parts
        ):
            raise ValueError(
                "Native model assets must be pinned beneath the owning project's models directory"
            )
        # The engine and packages stay Root-installed. Only selected weights and
        # model-specific caches belong under project/models.
        for path in (engine, *engine.parents):
            info = path.stat()
            if info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError("Native inference engine path is not protected")
        deployment = deployment_from_content(selected["deployment"])
        raw = sys.stdin.buffer.read(8193)
        if len(raw) > 8192:
            raise ValueError("Native inference work requires a bounded port value")
        work = document(raw)
        # Reuse the same template, embedded tokenizer, GGUF hash and usage
        # checks as the existing native model worker. No scripted model path.
        run_work(
            NativeModelPorts(work),
            deployment.to_dict(),
            selected["engine_sha256"],
            inference=partial(
                run_inference,
                engine_root=engine,
                model_root=models,
                engine_library=library,
                expected_asset_uid=0,
            ),
        )
        return 0
    except Exception:
        # No prompt, model data, environment or backend diagnostic is printed.
        print("Native model inference refused or unconfirmed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
