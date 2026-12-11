"""Materialize an installed native runtime without recopying its local files over SMB.

The installed thin runtime is authoritative. Its real files are copied locally;
only its referenced bulk files cross the share. A second namespace of hardlinks
preserves relative library/header lookup paths. Every resolved byte is checked.
The existing input stager still verifies weights and selects the same runtime.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any

from potbot.domain.errors import CapabilityUnavailableError, StateMismatchError
from potbot.evaluation.benchmark_journal import save_json
from potbot.evaluation.local_campaign import sha256

BASE_STAGER_SHA256 = "b5fe9a3cc8ac465c17386a498817cfc0db9edae42960e49363eb39683e38f642"
CACHE_NAME = "vllm-native-recovery-20261129"


def require_host_staging_capacity(
    root: Path, model: dict[str, Any], plan: dict[str, Any]
) -> dict[str, Any]:
    """Check the real host backing volume, not the VHD's virtual free capacity."""
    config = plan.get("host_storage_capacity")
    if not isinstance(config, dict):
        raise StateMismatchError("The host backing-volume capacity contract is required")
    probe = Path(config["free_space_path"])
    reserve = config["reserve_bytes"]
    runtime = config["runtime_cache_bytes"] if model["runtime"] == "vllm" else 0
    if (
        not probe.is_absolute()
        or probe.resolve() != probe
        or probe.is_symlink()
        or type(reserve) is not int
        or reserve <= 0
        or type(runtime) is not int
        or runtime < 0
    ):
        raise StateMismatchError("Host backing-volume capacity contract is invalid")
    staged = (
        model["weights_bytes"]
        if model["runtime"] == "llama.cpp"
        else sum(item["bytes"] for item in model["checkpoint_receipt"]["files"].values())
    )
    if model["runtime"] == "llama.cpp" and plan.get("gguf_weight_source") == "installed_read_only":
        staged = 0
    available = shutil.disk_usage(probe).free
    required = staged + runtime + reserve
    receipt = {
        "host_free_space_path": str(probe),
        "host_available_bytes": available,
        "model_staging_bytes": staged,
        "runtime_cache_budget_bytes": runtime,
        "reserve_bytes": reserve,
        "required_bytes": required,
        "admitted": available >= required,
        "virtual_disk_free_space_used_for_admission": False,
    }
    save_json(root / (model["id"] + "-host-capacity.json"), receipt)
    if not receipt["admitted"]:
        raise CapabilityUnavailableError(
            f"Host backing volume has {available} bytes; staging and reserve require {required}"
        )
    return receipt


def prepare_runtime_cache(root: Path, runtime: dict[str, Any], copier: Any) -> dict[str, Any]:
    if os.name != "posix":
        raise CapabilityUnavailableError("Native runtime cache preparation requires Linux")
    source, original_bulk = Path(runtime["runtime"]), Path(runtime["bulk_packages"])
    cache = root / "models/runtime" / CACHE_NAME
    if any(p.resolve() != p or p.is_symlink() for p in (root, source, original_bulk)):
        raise StateMismatchError("Runtime cache paths must be canonical")
    if source.is_relative_to(cache) or original_bulk.is_relative_to(cache) or cache.exists():
        raise StateMismatchError("A fresh owned cache and preserved runtime originals are required")
    cache.mkdir(parents=True, exist_ok=False)
    save_json(cache / "research-cache-owner.json", {"root": str(root), "source_runtime": runtime})
    started = time.monotonic()
    packages, bulk = cache / "packages", cache / "bulk"
    shutil.copytree(source, packages, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
    bulk.mkdir()
    real_hashes: dict[str, str] = {}
    copies: dict[str, Any] = {}
    relocated: list[str] = []
    links: list[Path] = []
    for parent, dirs, names in os.walk(source, followlinks=False):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in [*dirs, *names]:
            original = Path(parent) / name
            relative = original.relative_to(source)
            local, mirrored = packages / relative, bulk / relative
            if original.is_symlink():
                target = os.readlink(original)
                if Path(target).is_absolute():
                    if not target.startswith(str(original_bulk) + "/"):
                        raise StateMismatchError("Runtime symlink escapes the installed bulk root")
                    incoming = Path(target)
                    if incoming.is_symlink() or not incoming.is_file():
                        raise StateMismatchError("Bulk reference is not a regular installed file")
                    replacement = bulk / incoming.relative_to(original_bulk)
                    if target not in copies:
                        copies[target] = copier(incoming, replacement, size=incoming.stat().st_size)
                        # Preserve installed executable bits on the private copy,
                        # removing write/special bits inherited from an SMB mount.
                        mode = incoming.stat().st_mode & 0o755
                        replacement.chmod(mode)
                        copies[target]["source_permission_mode"] = incoming.stat().st_mode & 0o7777
                        copies[target]["native_permission_mode"] = (
                            replacement.stat().st_mode & 0o7777
                        )
                        if copies[target].get("sha256") != sha256(replacement):
                            raise StateMismatchError(
                                "Bulk runtime copy failed independent readback"
                            )
                    local.unlink()
                    local.symlink_to(replacement)
                    if mirrored != replacement:
                        mirrored.parent.mkdir(parents=True, exist_ok=True)
                        mirrored.symlink_to(replacement)
                    relocated.append(relative.as_posix())
                else:
                    lexical = Path(os.path.abspath(original.parent / target))
                    if not lexical.is_relative_to(source):
                        raise StateMismatchError("Relative runtime symlink escapes its namespace")
                    mirrored.parent.mkdir(parents=True, exist_ok=True)
                    mirrored.symlink_to(target, target_is_directory=original.is_dir())
                links.append(local)
                if mirrored.is_symlink():
                    links.append(mirrored)
            elif original.is_dir():
                mirrored.mkdir(parents=True, exist_ok=True)
            elif original.is_file():
                digest = sha256(original)
                if sha256(local) != digest or local.is_symlink():
                    raise StateMismatchError("Local runtime copy differs from its installed source")
                mirrored.parent.mkdir(parents=True, exist_ok=True)
                os.link(local, mirrored)
                real_hashes[relative.as_posix()] = digest
            else:
                raise StateMismatchError("Unsupported entry in installed runtime")
    for path in links:
        resolved = path.resolve(strict=True)
        if not (resolved.is_relative_to(packages) or resolved.is_relative_to(bulk)):
            raise StateMismatchError("Prepared runtime link escapes the owned cache")
    receipt = {
        "source_runtime": runtime,
        "owner_root": str(root),
        "optimized_referenced_copy": True,
        "local_file_sha256": real_hashes,
        "bulk_copies": list(copies.values()),
        "referenced_bulk_bytes": sum(row["bytes"] for row in copies.values()),
        "local_files": len(real_hashes),
        "referenced_bulk_files": len(copies),
        "relocated_links": relocated,
        "seconds": round(time.monotonic() - started, 3),
        "originals_preserved": True,
    }
    save_json(root / "referenced-runtime-cache.json", receipt)
    # This is a verified copy marker, never a model qualification/completion marker.
    save_json(cache / "native-copy.json", {**receipt, "files": list(copies.values())})
    return receipt


def release_runtime_cache(root: Path, runtime: dict[str, Any], directory: Path) -> None:
    cache = root / "models/runtime" / CACHE_NAME
    if not cache.exists():
        return
    owner = json.loads((cache / "research-cache-owner.json").read_bytes())
    if (
        cache.resolve() != cache
        or cache.is_symlink()
        or not cache.is_relative_to(root / "models")
        or cache.stat().st_uid != os.getuid()
        or owner != {"root": str(root), "source_runtime": runtime}
    ):
        raise StateMismatchError("Refuse to release a cache with different ownership")
    shutdown_file = directory / "runtime-shutdown.json"
    if shutdown_file.exists():
        shutdown = json.loads(shutdown_file.read_bytes())
        if shutdown.get("exit_verified") is not True:
            raise StateMismatchError("Model runtime exit must be verified before cache release")
    else:
        if (directory / "startup.json").exists() or (directory / "server.log").exists():
            raise StateMismatchError("A started model has no verified shutdown receipt")
        shutdown = {"started": False, "exit_verified": True}
    receipt = {"cache": str(cache), "verified_shutdown": shutdown, "released": False}
    save_json(directory / "runtime-cache-release.json", receipt)
    shutil.rmtree(cache)
    receipt["released"] = not cache.exists()
    save_json(directory / "runtime-cache-release.json", receipt)


class NativeInputs:
    """Compose the canonical input stager with verified reference-only preparation."""

    def __init__(self, root: Path, run_id: str) -> None:
        self.root = Path(root)
        helper = self.root / "source/scripts/input_staging.py"
        if sha256(helper) != BASE_STAGER_SHA256:
            raise StateMismatchError("Canonical native input stager identity changed")
        spec = importlib.util.spec_from_file_location("research_base_native_inputs", helper)
        if spec is None or spec.loader is None:
            raise StateMismatchError("Canonical input stager could not be loaded")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.base: Any = module.NativeInputs(self.root, run_id)
        self.plan: dict[str, Any] | None = None
        self.borrowed: dict[str, Path] = {}

    def __call__(self, model: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any]:
        self.plan = plan
        self.base.plan = plan
        require_host_staging_capacity(self.root, model, plan)
        if (
            model["runtime"] == "llama.cpp"
            and plan.get("gguf_weight_source") == "installed_read_only"
        ):
            source = Path(model["weights_path"])
            if (
                source.resolve() != source
                or source.is_symlink()
                or not (os.statvfs(source).f_flag & os.ST_RDONLY)
            ):
                raise StateMismatchError(
                    "Installed weight borrowing requires a canonical read-only filesystem"
                )
            self.borrowed[model["id"]] = source
            save_json(
                self.root / (model["id"] + "-read-only-weights.json"),
                {
                    "source": str(source),
                    "temporary_weight_copy_bytes": 0,
                    "source_filesystem_read_only": True,
                    "qualification": "Full weight hash is checked by the native controller before loading and again after verified model exit",
                },
            )
            return {"weights_path": source, "weights_borrowed_read_only": True}
        if model["runtime"] == "vllm":
            prepare_runtime_cache(self.root, plan["vllm_runtime"], self.base.copy)
        result: dict[str, Any] = self.base(model, plan)
        return result

    def cleanup(self, model: dict[str, Any], overrides: dict[str, Any]) -> None:
        self.base.cleanup(model, overrides)
        source = self.borrowed.pop(model["id"], None)
        if source is not None:
            digest = sha256(source)
            unchanged = digest == model["weights_sha256"]
            save_json(
                self.root / (model["id"] + "-read-only-release.json"),
                {
                    "source": str(source),
                    "source_unchanged": unchanged,
                    "post_shutdown_sha256": digest,
                    "original_preserved": True,
                    "temporary_weight_copy_bytes": 0,
                },
            )
            if not unchanged:
                raise StateMismatchError("Borrowed installed weights changed during inference")
        if model["runtime"] == "vllm" and self.plan is not None:
            release_runtime_cache(
                self.root, self.plan["vllm_runtime"], Path(self.plan["output"]) / model["id"]
            )
