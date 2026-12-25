"""Constrain Git reads, candidate materialisation and checks to the active sandbox."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import subprocess
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from potbot.domain.errors import (
    CapabilityUnavailableError,
    InvalidInputError,
    OperationTimeoutError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.domain.serialization import canonical_json
from potbot.tools.coding_linux import CHECKS, FIXTURE_OPS
from potbot.tools.repository_snapshot import RepositorySnapshot, SnapshotProfile, safe_relative_path
from potbot.tools.sandbox_environment import launcher_environment, windows_launcher_environment
from potbot.tools.temporary import TemporaryDirectory
from potbot.workspace_sandbox import WorkspaceSandbox

_BOOT = """import hashlib,os,sys,runpy,pathlib
p=pathlib.Path(sys.argv[1])
if p.is_absolute() or '..' in p.parts or p.resolve()!=pathlib.Path.cwd()/p:
 raise SystemExit(2)
try:
 with p.open('rb') as f:
  data=f.read(1024*1024)
except (FileNotFoundError,PermissionError):
 sys.stderr.write('POTBOT_CODING_WORKSPACE_ARTIFACT_UNAVAILABLE\\n')
 raise SystemExit(3)
if len(data)==1024*1024 or hashlib.sha256(data).hexdigest()!=sys.argv[2]:
 raise SystemExit(2)
# Only the verified bytes can enter the trusted controller. Never reopen the
# writable workspace archive as host code after verifying its digest.
fd=os.memfd_create('potbot-coding')
with os.fdopen(fd,'wb',closefd=False) as f:
 f.write(data)
sys.argv=[str(p),'controller',str(p)]
runpy.run_path('/proc/self/fd/'+str(fd),run_name='__main__')
"""


_MOUNT_UNAVAILABLE = b"POTBOT_CODING_WORKSPACE_ARTIFACT_UNAVAILABLE"


class CodingRunnerUnavailableError(CapabilityUnavailableError):
    """Bounded operator diagnostic; no path, distro name or native stderr."""

    MESSAGES = {
        "runner_assignment_missing": "Configure an explicit Linux coding runner.",
        "runner_assignment_invalid": "The configured coding runner name is invalid.",
        "runner_platform_unsupported": "The coding controller needs a supported Linux backend.",
        "runner_workspace_mount_unavailable": (
            "The assigned runner cannot read the verified workspace artifact. "
            "Check the registered workspace mount and access before retrying."
        ),
    }

    def __init__(self, reason_code: str) -> None:
        if reason_code not in self.MESSAGES:
            raise ValueError("Unknown coding runner diagnostic")
        self.reason_code = reason_code
        super().__init__(self.MESSAGES[reason_code])


def coding_runner_assignment(platform: str, distribution: str | None) -> dict[str, Any]:
    """Report assignment, never infer successful sandbox or model qualification."""
    if platform == "win32":
        if not distribution:
            state = "runner_assignment_missing"
        elif not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", distribution):
            state = "runner_assignment_invalid"
        else:
            state = "explicit_assignment_unverified"
    elif platform == "linux":
        state = "native_linux_unverified"
    else:
        state = "runner_platform_unsupported"
    return {
        "state": state,
        "blocked": state in CodingRunnerUnavailableError.MESSAGES,
        "preflight_required": True,
    }


def coding_transport_failure(returncode: int, stderr: bytes) -> None:
    if returncode == 3 and stderr.strip() == _MOUNT_UNAVAILABLE:
        raise CodingRunnerUnavailableError("runner_workspace_mount_unavailable")
    if returncode:
        raise CapabilityUnavailableError("The assigned Linux workspace adapter failed")


def package(path: Path, *, fixture: bool = False) -> str:
    """A small controller-owned zipapp. Neither workspace nor system packages are imported."""
    root = Path(__file__).resolve().parents[1]
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as bundle:
        for folder in ("potbot", "potbot/domain", "potbot/tools"):
            bundle.writestr(folder + "/__init__.py", "")
        if fixture:
            bundle.writestr("potbot/evaluation/__init__.py", "")
            bundle.write(
                root / "evaluation/repository_fixture.py", "potbot/evaluation/repository_fixture.py"
            )
        for name in (
            "domain/errors",
            "domain/serialization",
            "tools/repository_snapshot",
            "tools/isolation",
            "tools/sandbox_environment",
            "tools/patch_worker",
            "tools/coding_linux",
        ):
            bundle.write(root / (name + ".py"), "potbot/" + name + ".py")
        bundle.writestr("__main__.py", "from potbot.tools.coding_linux import main\nmain()\n")
    with path.open("xb") as out:
        out.write(data.getvalue())
    return hashlib.sha256(data.getvalue()).hexdigest()


def portable(path: str) -> str:
    safe_relative_path(path)
    if len(path) > 240 or any(
        not re.fullmatch(r"[A-Za-z0-9_.-]+", p)
        or p.endswith(".")
        or re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?", p)
        for p in path.split("/")
    ):
        raise InvalidInputError("Unsupported filename in coding snapshot")
    return path


class CodingSandbox:
    def __init__(
        self,
        active: Callable[[], WorkspaceSandbox],
        directory: str,
        distribution: str | None = None,
    ):
        self.active = active
        self.sandbox = active()
        self.directory = portable(directory)
        self.distribution = distribution
        self.authorized: Callable[[], bool] | None = None

    def confirm(self) -> WorkspaceSandbox:
        if self.authorized is not None and not self.authorized():
            from potbot.domain.errors import OperationCancelledError

            raise OperationCancelledError("Active coding job stopped")
        current = self.active()
        if current != self.sandbox:
            raise ScopeDeniedError("The active workspace has changed")
        return current

    def _call(
        self, directory: Path, operation: str, payload: dict[str, Any]
    ) -> tuple[int, bytes, str]:
        sandbox = self.confirm()
        if operation in FIXTURE_OPS:
            area = "tests"
        elif operation == "capture":
            area = "tests" if directory.is_relative_to(sandbox.path("tests")) else "repository"
        else:
            area = "repository" if operation == "inspect" else "candidates"
        checked = sandbox.confine(directory, area=area, must_exist=True)
        if checked != directory or not directory.is_dir():
            raise ScopeDeniedError("Workspace directory is not canonical")
        with TemporaryDirectory(dir=sandbox.path("tmp")) as tmp:
            archive = Path(tmp) / "worker.pyz"
            digest = package(archive, fixture=operation in FIXTURE_OPS)
            assignment = coding_runner_assignment(sys.platform, self.distribution)
            if assignment["blocked"]:
                raise CodingRunnerUnavailableError(assignment["state"])
            if sys.platform == "win32":
                assert self.distribution is not None
                transport_env = windows_launcher_environment()
                prefix = [
                    str(Path(transport_env["SystemRoot"]) / "System32" / "wsl.exe"),
                    "--distribution",
                    self.distribution,
                    "--cd",
                    str(sandbox.root),
                    "--exec",
                    "/usr/bin/env",
                    "-i",
                    "PATH=/usr/local/bin:/usr/bin:/bin",
                    "python3",
                ]
            elif sys.platform == "linux":
                transport_env = launcher_environment()
                prefix = [sys.executable]
            else:
                raise CapabilityUnavailableError("A workspace Linux backend is required")
            request = {
                "area": area,
                "directory": checked.relative_to(sandbox.path(area)).as_posix(),
                "operation": operation,
                "input": payload,
            }
            try:
                response = subprocess.run(
                    [
                        *prefix,
                        "-IB",
                        "-c",
                        _BOOT,
                        archive.relative_to(sandbox.root).as_posix(),
                        digest,
                    ],
                    cwd=sandbox.root,
                    env=transport_env,
                    input=json.dumps(request).encode(),
                    capture_output=True,
                    timeout=200 if operation == "capture" else 60,
                )
                coding_transport_failure(response.returncode, response.stderr)
                result = json.loads(response.stdout)
                if result.get("error") == "timeout":
                    raise OperationTimeoutError("Workspace command timed out")
                if "error" in result:
                    raise CapabilityUnavailableError("Isolated command unavailable or oversized")
                self.confirm()
                return (
                    result["exit"],
                    base64.b64decode(result["output"], validate=True),
                    result["isolation"],
                )
            except subprocess.TimeoutExpired:
                raise OperationTimeoutError("Workspace transport timed out") from None
            except (OSError, KeyError, ValueError):
                raise CapabilityUnavailableError(
                    "The workspace adapter returned invalid evidence"
                ) from None

    def fixture(
        self, action: str, path: Path, *, variant: str = "baseline", token: str | None = None
    ) -> dict[str, Any]:
        """Developer CLI only. The agent catalogue never exposes fixture operations."""
        operation = "fixture-" + action
        if operation not in FIXTURE_OPS:
            raise InvalidInputError("Unknown fixture action")
        sandbox = self.confirm()
        source = sandbox.confine(path, area="tests", must_exist=action != "create")
        if source != path:
            raise ScopeDeniedError("Fixture path is not canonical")
        if action == "create":
            work = sandbox.path("tests")
            payload: dict[str, Any] = {
                "parent": source.relative_to(work).as_posix(),
                "variant": variant,
            }
        else:
            if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token):
                raise ScopeDeniedError("Invalid fixture ownership token")
            if not re.fullmatch(r"fixture-[0-9a-f]{32}", source.name):
                raise ScopeDeniedError("Invalid fixture child")
            work = source.parent if action == "cleanup" else source
            payload = {"name": source.name, "token": token}
        code, raw, _ = self._call(work, operation, payload)
        if code:
            raise ScopeDeniedError("Isolated fixture operation denied or unavailable")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise InvalidInputError("Invalid fixture response")
        if action == "create":
            name = result.pop("child")
            if not re.fullmatch(r"fixture-[0-9a-f]{32}", name):
                raise InvalidInputError("Invalid fixture identity")
            result["path"] = str(sandbox.confine(source / name, area="tests", must_exist=True))
        elif action == "cleanup":
            result["removed"] = str(source)
        return result

    def capture_state(
        self, source: Path, profile: SnapshotProfile | None, committed_ref: str | None
    ) -> RepositorySnapshot:
        """Capture the legacy repository profile through the same read-only worker."""
        if profile is not None and not isinstance(profile, SnapshotProfile):
            raise InvalidInputError("An explicit snapshot profile is required.")
        code, raw, _ = self._call(
            source,
            "capture",
            {"profile": (profile or SnapshotProfile()).to_dict(), "ref": committed_ref},
        )
        if code:
            raise InvalidInputError("Isolated Git snapshot unavailable")
        return RepositorySnapshot(raw)

    def capture(self, tracked: bool) -> tuple[RepositorySnapshot, list[str]]:
        code, raw, _ = self._call(
            self.sandbox.path("repository") / self.directory, "inspect", {"tracked": tracked}
        )
        if code:
            raise InvalidInputError(
                "Requires a stable Git repository without conflicts, links or submodules, up to 512 files and 1 MiB"
            )
        result = json.loads(raw)
        snapshot = RepositorySnapshot(canonical_json(result["snapshot"]).encode())
        files = snapshot.manifest["files"]
        if (
            not files
            or len(files) > 512
            or sum(x["size"] for x in files) > 1048576
            or any(x["kind"] != "file" for x in files)
            or len({portable(x["path"]).casefold() for x in files}) != len(files)
        ):
            raise InvalidInputError("Unsupported repository contents")
        return snapshot, result["dirty"]

    def verify(
        self, snapshot: RepositorySnapshot, changes: dict[str, str], diff: str, checks: list[str]
    ) -> list[dict[str, Any]]:
        if not checks or set(checks) - CHECKS.keys() or bool(diff) != bool(changes):
            raise ScopeDeniedError("Missing or unapproved check or patch")
        sandbox = self.confirm()
        with TemporaryDirectory(dir=sandbox.path("candidates")) as tmp:
            work = Path(tmp)
            original = {}
            for item in json.loads(snapshot.payload)["files"]:
                name = portable(item["path"])
                path = work / name
                path.parent.mkdir(exist_ok=True, parents=True)
                sandbox.confine(path, area="candidates")
                original[name] = base64.b64decode(item["data"], validate=True)
                with path.open("xb") as out:
                    out.write(original[name])
                if sys.platform == "linux":
                    path.chmod(item["mode"])
            if diff:
                if not changes.keys() <= original.keys():
                    raise ScopeDeniedError("Unknown patch target")
                code, _, _ = self._call(
                    work,
                    "patch",
                    {
                        "schema_version": 1,
                        "patch_base64": base64.b64encode(diff.encode()).decode(),
                        "permitted_paths": sorted(changes),
                    },
                )
                if code:
                    raise InvalidInputError("Git rejected this patch")

            def validate() -> None:
                names = {p.relative_to(work).as_posix() for p in work.rglob("*") if not p.is_dir()}
                if names != original.keys() or any(
                    sandbox.confine(work / name, area="candidates", must_exist=True) != work / name
                    or (work / name).read_bytes()
                    != (changes[name].encode() if name in changes else data)
                    for name, data in original.items()
                ):
                    raise StateMismatchError("Candidate bytes differ from the proposed change")

            validate()
            reports = []
            for check in checks:
                code, output, identity = self._call(work, check, {})
                validate()
                text = output.decode("utf-8", "replace").replace("\0", "")
                # A traceback must not forward the host mount prefix into the prompt.
                text = re.sub(
                    r'(?m)(File ")([^"\n]*/candidates/' + re.escape(work.name) + r"/)",
                    r"\1./",
                    text,
                )
                count = re.search(r"(?m)^Ran ([0-9]+) tests? in ", text)
                passed = code == 0 and (
                    check != "unittest"
                    or (count is not None and int(count[1]) > 0 and text.rstrip().endswith("OK"))
                )
                reports.append(
                    {
                        "check": check,
                        "passed": passed,
                        "exit": code,
                        "output": text[-2400:],
                        "truncated": len(text) > 2400,
                        "isolation": identity,
                        "sha256": hashlib.sha256(output).hexdigest(),
                    }
                )
            return reports
