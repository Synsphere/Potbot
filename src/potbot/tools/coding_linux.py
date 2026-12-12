"""Linux side of the workspace coding adapter. No shell or user-supplied argv."""

from __future__ import annotations

import base64
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.tools.isolation import BubblewrapBackend, require_isolated_launch
from potbot.tools.repository_snapshot import (
    MAX_BYTES,
    SnapshotProfile,
    _git,
    capture_snapshot,
    safe_relative_path,
)
from potbot.tools.sandbox_environment import launcher_environment

MAX_CAPTURE = 2 * 1024 * 1024
FIXTURE_OPS = frozenset({"fixture-create", "fixture-check", "fixture-repair", "fixture-cleanup"})
WORKER_OPS = {"patch", "inspect", "capture"} | FIXTURE_OPS
CHECKS = {
    "unittest": ("-m", "unittest", "discover", "-v"),
    "syntax": (
        "-I",
        "-c",
        "import pathlib; files=list(pathlib.Path('.').rglob('*.py')); assert files; [compile(p.read_bytes(),str(p),'exec') for p in files]; print('Compiled',len(files),'files')",
    ),
}


def inspect_repository(tracked: bool) -> None:
    root = Path.cwd()
    if not (root / ".git").is_dir() or (root / ".git").is_symlink():
        raise InvalidInputError("Requires a complete Git checkout")
    revision = _git(root, "rev-parse", "--verify", "HEAD").decode().strip()
    if _git(root, "ls-files", "-u", max_output=65536):
        raise InvalidInputError("Resolve conflicts before coding")
    listing = _git(root, "ls-tree", "-rlz", revision, max_output=262144).split(b"\0")
    if (
        len(listing) > 513
        or sum(int(x.split(b"\t", 1)[0].split()[-1]) for x in listing if x) > 1048576
    ):
        raise InvalidInputError("Snapshot exceeds the small project profile")
    snapshot = capture_snapshot(root, committed_ref=None if tracked else revision)
    if snapshot.manifest["commit_id"] != revision or snapshot.manifest["submodules"]:
        raise InvalidInputError("Invalid Git revision or submodules")
    dirty = _git(
        root,
        "status",
        "--porcelain=v1",
        "-z",
        "--no-renames",
        "--untracked-files=normal",
        max_output=65536,
    )
    print(
        json.dumps(
            {
                "snapshot": json.loads(snapshot.payload),
                "dirty": [p.decode() for p in dirty.split(b"\0") if p],
            }
        )
    )


def launch(archive: Path, request: dict[str, Any]) -> dict[str, Any]:
    root = Path.cwd()
    area = request["area"]
    operation = request["operation"]
    if operation in FIXTURE_OPS:
        if area != "tests":
            raise InvalidInputError("Invalid fixture area")
    elif operation == "capture":
        if area not in {"repository", "tests"}:
            raise InvalidInputError("Invalid snapshot area")
    elif area != ("repository" if operation == "inspect" else "candidates"):
        raise InvalidInputError("Invalid workspace area")
    work = root / area
    if request["directory"] != "." or operation not in {
        "capture",
        "fixture-create",
        "fixture-cleanup",
    }:
        work = work / safe_relative_path(request["directory"])
    if work.resolve(strict=True) != work or not work.is_dir():
        raise InvalidInputError("Workspace path changed")
    # Never allow the caller to pick a command, interpreter, mount or environment.
    interpreter = sys.executable
    if operation in CHECKS:
        argv = (interpreter, "-B", *CHECKS[operation])
    elif operation in WORKER_OPS:
        argv = (interpreter, "-IB", str(archive), operation)
    else:
        raise InvalidInputError("Unsupported operation")
    limit = MAX_BYTES * 2 + 1 if operation == "capture" else MAX_CAPTURE
    with (
        os.fdopen(os.memfd_create("coding-status"), "w+b") as status,
        os.fdopen(os.memfd_create("coding-output"), "w+b") as output,
    ):
        launch_spec = BubblewrapBackend().prepare(
            argv=argv,
            workspace_root=work,
            cwd=work,
            sandbox_root=root,
            read_only_roots=(archive,) if operation in WORKER_OPS else (),
            writable_roots=(),
            read_only_workspace=operation
            not in {"patch", "fixture-create", "fixture-cleanup", "fixture-repair"},
            status_fd=status.fileno(),
            memory_bytes=(1024 if operation == "capture" else 512) * 1024**2,
            cpu_seconds=120 if operation == "capture" else 20,
            max_file_bytes=limit,
            max_open_files=128,
        )
        try:
            require_isolated_launch(launch_spec, argv, status.fileno())
            process = subprocess.Popen(
                launch_spec.argv,
                cwd=work,
                env=launcher_environment(),
                pass_fds=launch_spec.pass_fds,
                stdin=subprocess.PIPE,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        finally:
            for fd in launch_spec.pass_fds:
                if fd != status.fileno():
                    os.close(fd)
        try:
            process.communicate(
                json.dumps(request["input"]).encode(), timeout=180 if operation == "capture" else 40
            )
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            return {"error": "timeout"}
        output.seek(0)
        raw = output.read(limit)
        status.seek(0)
        # A launcher failure must never count as a failing baseline test.
        if b'"child-pid"' not in status.read(4096) or raw.startswith((b"bwrap:", b"prlimit:")):
            return {"error": "isolation"}
        if len(raw) >= limit:
            return {"error": "output_limit"}
        return {
            "exit": process.returncode,
            "output": base64.b64encode(raw).decode(),
            "isolation": launch_spec.identity,
        }


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "controller":
        print(json.dumps(launch(Path(sys.argv[2]).resolve(strict=True), json.load(sys.stdin))))
    elif sys.argv[1] == "inspect":
        inspect_repository(json.load(sys.stdin)["tracked"])
    elif sys.argv[1] == "capture":
        payload = json.load(sys.stdin)
        snapshot = capture_snapshot(
            Path.cwd(),
            profile=SnapshotProfile.from_dict(payload["profile"]),
            committed_ref=payload["ref"],
        )
        sys.stdout.buffer.write(snapshot.payload)
    elif sys.argv[1] in FIXTURE_OPS:
        from potbot.evaluation.repository_fixture import fixture_step

        print(json.dumps(fixture_step(sys.argv[1], json.load(sys.stdin))))
    elif sys.argv[1] == "patch":
        from potbot.tools.patch_worker import main as patch

        raise SystemExit(patch())
    else:
        raise InvalidInputError("Unknown coding operation")
