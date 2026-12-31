#!/usr/bin/env python3
"""Build and smoke-test exact-tag source-preview distributions, without registry writes."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from pathlib import Path

from potbot.tools.temporary import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def run(*command: str, cwd: Path = ROOT) -> None:
    scratch = TemporaryDirectory(prefix="potbot-release-process-", dir=ROOT / ".potbot/temporary")
    with scratch:
        subprocess.run(command, cwd=cwd, env=scratch.environment(), check=True, timeout=240)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument(
        "--allow-working-tree", action="store_true", help="Local candidate smoke only"
    )
    args = parser.parse_args()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    if args.tag != "v" + version or not re.fullmatch(r"v\d+\.\d+\.\d+(?:\.dev\d+)?", args.tag):
        raise SystemExit("Release tag must exactly match the owned source version")
    if f'__version__ = "{version}"' not in (ROOT / "src/potbot/__init__.py").read_text():
        raise SystemExit("Runtime and project versions disagree")
    dirty = subprocess.check_output(["git", "status", "--porcelain=v1"], cwd=ROOT, text=True)
    if dirty and not args.allow_working_tree:
        raise SystemExit("A release build requires a clean exact source revision")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise SystemExit("Release output must be fresh; never overwrite distributions")
    scratch = ROOT / ".potbot/release-tmp"
    scratch.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=scratch) as temporary:
        probe = Path(temporary) / "probe"
        probe.write_bytes(b"release-probe")
        if probe.read_bytes() != b"release-probe":
            raise SystemExit("Release temporary-directory preflight failed")
        moved = probe.with_name("renamed")
        probe.replace(moved)
        moved.unlink()
    from potbot.evaluation.cloud_stateful_creator_catalogue import (
        load_bundled_cloud_stateful_quality,
        verify_cloud_stateful_sources,
    )
    from potbot.evaluation.cloud_stateful_creator_catalogue import (
        release_resource_names as cloud_stateful_resource_names,
    )
    from potbot.evaluation.cloud_stateful_creator_catalogue import (
        release_smoke_code as cloud_stateful_smoke_code,
    )
    from potbot.evaluation.feasibility_creator_catalogue import (
        load_bundled_feasibility_quality,
        verify_feasibility_sources,
    )
    from potbot.evaluation.feasibility_creator_catalogue import (
        release_resource_names as feasibility_resource_names,
    )
    from potbot.evaluation.feasibility_creator_catalogue import (
        release_smoke_code as feasibility_smoke_code,
    )
    from potbot.evaluation.offline_model_qualifications import load_catalogue
    from potbot.evaluation.publisher_release_catalogue import (
        EVIDENCE_FILE,
        SPECIALIZATION,
        load_bundled_creator_quality,
    )
    from potbot.evaluation.selector_creator_catalogue import (
        load_bundled_selector_quality,
        release_resource_names,
        release_smoke_code,
        verify_source_resources,
    )

    verify_cloud_stateful_sources()
    cloud_stateful = load_bundled_cloud_stateful_quality()
    verify_feasibility_sources()
    feasibility = load_bundled_feasibility_quality()
    verify_source_resources()
    selector = load_bundled_selector_quality()
    creator = load_bundled_creator_quality()
    creator_rows = [x for x in load_catalogue() if x["specialization"] == SPECIALIZATION]
    if bool(creator) != bool(creator_rows):
        raise SystemExit("Creator qualification catalogue/evidence missing or unmatched")
    creator_files = {}
    if creator:
        for name in (EVIDENCE_FILE, "offline_model_qualifications.json"):
            rel = "potbot/evaluation/" + name
            raw = (ROOT / "src" / rel).read_bytes()
            creator_files[rel] = raw
    for name in release_resource_names(qualified=bool(selector)):
        rel = "potbot/evaluation/" + name
        creator_files[rel] = (ROOT / "src" / rel).read_bytes()
    for name in feasibility_resource_names(qualified=bool(feasibility)):
        rel = "potbot/evaluation/" + name
        creator_files[rel] = (ROOT / "src" / rel).read_bytes()
    for name in cloud_stateful_resource_names(qualified=bool(cloud_stateful)):
        rel = "potbot/evaluation/" + name
        creator_files[rel] = (ROOT / "src" / rel).read_bytes()
    run("uv", "build", "--sdist", "--wheel", "--out-dir", str(output))
    wheels, sources = list(output.glob("*.whl")), list(output.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sources) != 1:
        raise SystemExit("Expected one wheel and one source distribution")
    with zipfile.ZipFile(wheels[0]) as wheel:
        metadata = next(name for name in wheel.namelist() if name.endswith(".dist-info/METADATA"))
        if f"\nVersion: {version}\n" not in wheel.read(metadata).decode("utf-8"):
            raise SystemExit("Wheel version differs from release source")
        for source in (
            "cogs/debugger.py",
            "debugging/cog_runtime.py",
            "controller/cog_work.py",
            "cogs/inventory.py",
            "controller/tool_inventory.py",
            "tools/inventory.py",
            "tools/semantic_contracts.py",
            "cogs/tool_contracts.py",
            "controller/tool_contracts.py",
            "cogs/execution.py",
            "controller/execution_cogs.py",
            "controller/execution_journal.py",
            "controller/execution_receipts.py",
            "tools/execution_contracts.py",
            "tools/execution_schemas.py",
            "tools/temporary.py",
            "tools/patch_worker.py",
            "persistence/execution_provenance_schema.py",
            "cogs/artifact_ranges.py",
            "controller/artifact_ranges.py",
            "tools/artifact_ranges.py",
            "persistence/artifact_ranges_schema.py",
            "cogs/artifact_uploads.py",
            "controller/artifact_uploads.py",
            "tools/artifact_uploads.py",
            "persistence/artifact_uploads_schema.py",
            "persistence/artifacts.py",
            "syn_release/mesh.py",
            "tools/released_syn_nodes.py",
            "tools/sandbox_cog_worker.py",
            "controller/execution_cogs.py",
        ):
            if wheel.read("potbot/" + source) != (ROOT / "src/potbot" / source).read_bytes():
                raise SystemExit("Wheel debugger source differs from build input")
        for name, raw in creator_files.items():
            if wheel.read(name) != raw:
                raise SystemExit("Wheel creator qualification evidence differs from release source")
        names = wheel.namelist()
        if len(names) != len(set(names)):
            raise SystemExit("Duplicate wheel entries make package contents ambiguous")
        skeleton = ROOT / "src/potbot/tools/agent_skeleton"
        for file in skeleton.rglob("*"):
            if file.is_file():
                member = "potbot/tools/agent_skeleton/" + file.relative_to(skeleton).as_posix()
                if member not in names or wheel.read(member) != file.read_bytes():
                    raise SystemExit("Installed Agent home skeleton differs from source")
    with tarfile.open(sources[0]) as source_archive:
        source_names = source_archive.getnames()
        for name, raw in creator_files.items():
            members = [member for member in source_names if member.endswith("/src/" + name)]
            if len(members) != 1:
                raise SystemExit(
                    "Source distribution creator qualification evidence missing or ambiguous"
                )
            stream = source_archive.extractfile(members[0])
            if stream is None or stream.read() != raw:
                raise SystemExit(
                    "Source distribution creator qualification evidence differs from source"
                )
    for name in [*names, *source_names]:
        parts = Path(name).parts
        if any(part.startswith("potbot-pytest-") for part in parts):
            raise SystemExit("Generated test scratch found in distribution")
        if "syn-node" in parts or "syn_node" in parts:
            raise SystemExit("Transitional Syn runtime found in Potbot distribution")
        if any(
            p
            in {
                ".codex",
                ".potbot",
                ".test-runs",
                ".venv",
                ".env",
                ".uv-cache",
                "__pycache__",
                ".pytest_cache",
                ".mypy_cache",
                ".ruff_cache",
                "node_modules",
                ".git",
                "target",
            }
            for p in parts
        ):
            raise SystemExit("Private/cache material found in distribution")
        if name.endswith((".safetensors", ".gguf", ".ckpt", ".pth", ".onnx")):
            raise SystemExit("Model weights found in distribution")
    with TemporaryDirectory(dir=scratch) as temporary:
        environment = Path(temporary) / "smoke"
        run("uv", "venv", "--python", sys.executable, str(environment))
        python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        # The installed Cog registry imports the shared provider contracts.
        # Resolve the wheel against the same pinned runtime as the launcher.
        requirements = Path(temporary) / "runtime.txt"
        run(
            "uv",
            "export",
            "--locked",
            "--no-dev",
            "--no-emit-project",
            "--quiet",
            "--output-file",
            str(requirements),
        )
        run(
            "uv",
            "pip",
            "install",
            "--python",
            str(python),
            "--require-hashes",
            "-r",
            str(requirements),
        )
        run("uv", "pip", "install", "--python", str(python), "--no-deps", str(wheels[0]))
        run("uv", "pip", "check", "--python", str(python))
        run(
            str(python),
            "-I",
            "-c",
            "import potbot, flowproviders; from danceflow_vibeflow import moves, cues, pondles; "
            "from potbot.cogs.registry import BoundCogRegistry; "
            f"assert potbot.__version__ == {version!r}; "
            "assert len(BoundCogRegistry.debugger().installed()) == 25; "
            "assert len(BoundCogRegistry.tool_inventory().installed()) == 5; "
            "assert len(BoundCogRegistry.tool_contracts().installed()) == 7; "
            "assert len(BoundCogRegistry.provenance().installed()) == 23; "
            "assert len(BoundCogRegistry.artifact_ranges().installed()) == 26; "
            "assert len(BoundCogRegistry.artifact_uploads().installed()) == 31; "
            "print('Clean wheel version and installed SYN Cog catalog verified'); "
            + (
                "from potbot.evaluation.publisher_release_catalogue import load_bundled_creator_quality; "
                "assert load_bundled_creator_quality() is not None; "
                "print('Installed exact creator qualification evidence verified')"
                if creator
                else ""
            )
            + ("; " if creator else "")
            + release_smoke_code(qualified=bool(selector))
            + "; "
            + feasibility_smoke_code(qualified=bool(feasibility))
            + "; "
            + cloud_stateful_smoke_code(qualified=bool(cloud_stateful)),
            cwd=Path(temporary),
        )
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    assets = {
        path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (*wheels, *sources)
    }
    manifest = output / "release-manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "version": version,
                "tag": args.tag,
                "source_commit": commit,
                "assets": assets,
                **(
                    {
                        "creator_qualification_evidence": {
                            name: hashlib.sha256(raw).hexdigest()
                            for name, raw in creator_files.items()
                        }
                    }
                    if creator_files
                    else {}
                ),
                "clean_wheel_smoke": "passed",
                "source_state": "working_tree_candidate" if dirty else "clean_commit",
                "registry_acceptance": "not_established_by_build",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    assets[manifest.name] = hashlib.sha256(manifest.read_bytes()).hexdigest()
    (output / "SHA256SUMS.txt").write_text(
        "".join(f"{digest}  {name}\n" for name, digest in sorted(assets.items())), encoding="ascii"
    )
    print(json.dumps({"version": version, "source_commit": commit, "assets": assets}, indent=2))


if __name__ == "__main__":
    main()
