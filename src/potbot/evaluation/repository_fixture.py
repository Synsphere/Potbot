"""Disposable real Git repositories for controller and verification tests.

The factory owns one UUID-named child. Its parent and caller sentinel remain
caller-owned. Cleanup needs both an intact marker and the original ownership
token; a familiar-looking directory name alone never authorizes deletion.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from potbot.domain.errors import DomainError, InvalidInputError, ScopeDeniedError
from potbot.tools.sandbox_environment import launcher_environment, windows_launcher_environment

MARKER_NAME = ".potbot-fixture.json"
SENTINEL_NAME = "caller-owned-sentinel.txt"
FAULTY_LINE = "    return sum(values) + offset - 1\n"
REPAIRED_LINE = "    return sum(values) + offset\n"


class FixtureVariant(StrEnum):
    BASELINE = "baseline"
    DIRTY_TRACKED = "dirty_tracked"
    UNTRACKED_INPUT = "untracked_input"
    PRE_EXISTING_FAILURE = "pre_existing_failure"


@dataclass(frozen=True, slots=True)
class RepositoryFixture:
    path: Path
    ownership_token: str
    fixture_id: UUID
    variant: FixtureVariant
    baseline_commit: str | None
    left_commit: str | None
    right_commit: str | None

    @property
    def sentinel_path(self) -> Path:
        return self.path.parent / SENTINEL_NAME

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "path": str(self.path),
            "ownership_token": self.ownership_token,
            "fixture_id": str(self.fixture_id),
            "variant": self.variant.value,
            "baseline_commit": self.baseline_commit,
            "left_commit": self.left_commit,
            "right_commit": self.right_commit,
        }


def _checked_path(path: Path) -> Path:
    # abspath normalizes dot components without following symlinks.
    result = Path(os.path.abspath(path))
    for part in (result, *result.parents):
        if part.is_symlink():
            raise ScopeDeniedError("fixture paths cannot traverse symlinks")
    return result


def _git(path: Path, *args: str) -> str:
    env = windows_launcher_environment() if os.name == "nt" else launcher_environment()
    # Fixtures must not inherit a developer's signing, hooks, or template setup.
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_TERMINAL_PROMPT"] = "0"
    result = subprocess.run(
        ["git", "-c", f"core.hooksPath={os.devnull}", *args],
        cwd=path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return result.stdout.strip()


def _write_marker(fixture: RepositoryFixture) -> None:
    marker = fixture.path / MARKER_NAME
    temp = fixture.path / (MARKER_NAME + ".tmp")
    with temp.open("x", encoding="utf-8") as stream:
        json.dump(fixture.to_dict(), stream, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temp.replace(marker)


def load_repository_fixture(path: Path, ownership_token: str) -> RepositoryFixture:
    """Validate ownership; partially initialized owned fixtures can be cleaned."""
    path = _checked_path(path)
    if not path.is_dir() or re.fullmatch(r"fixture-[0-9a-f]{32}", path.name) is None:
        raise ScopeDeniedError("target is not an owned fixture child")
    marker = path / MARKER_NAME
    if marker.is_symlink() or not marker.is_file():
        raise ScopeDeniedError("fixture ownership marker is missing or unsafe")
    try:
        value = json.loads(marker.read_text(encoding="utf-8"))
        expected = {
            "schema_version",
            "path",
            "ownership_token",
            "fixture_id",
            "variant",
            "baseline_commit",
            "left_commit",
            "right_commit",
        }
        if not isinstance(value, dict) or set(value) != expected:
            raise ValueError("invalid marker fields")
        if type(value["schema_version"]) is not int or value["schema_version"] != 1:
            raise ValueError("unsupported marker version")
        fixture_id = UUID(value["fixture_id"])
        variant = FixtureVariant(value["variant"])
        if value["path"] != str(path) or path.name != f"fixture-{fixture_id.hex}":
            raise ValueError("fixture path does not match ownership record")
        token = value["ownership_token"]
        if not isinstance(token, str) or re.fullmatch(r"[0-9a-f]{64}", token) is None:
            raise ValueError("invalid ownership token")
        if not isinstance(ownership_token, str) or not secrets.compare_digest(
            token, ownership_token
        ):
            raise ValueError("ownership token does not match")
        for key in ("baseline_commit", "left_commit", "right_commit"):
            if value[key] is not None and (
                not isinstance(value[key], str)
                or re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value[key]) is None
            ):
                raise ValueError("invalid commit identity")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ScopeDeniedError("fixture ownership could not be established") from exc
    return RepositoryFixture(
        path,
        token,
        fixture_id,
        variant,
        value["baseline_commit"],
        value["left_commit"],
        value["right_commit"],
    )


def _validate(fixture: RepositoryFixture) -> RepositoryFixture:
    loaded = load_repository_fixture(fixture.path, fixture.ownership_token)
    if loaded != fixture:
        raise ScopeDeniedError("fixture handle does not match its ownership record")
    return loaded


def create_repository_fixture(
    parent: Path,
    variant: FixtureVariant | str = FixtureVariant.BASELINE,
) -> RepositoryFixture:
    """Create one repository; each instance has an independent initial history."""
    try:
        variant = FixtureVariant(variant)
    except (ValueError, TypeError) as exc:
        raise InvalidInputError("unknown repository fixture variant") from exc
    parent = _checked_path(parent)
    parent.mkdir(parents=True, exist_ok=True)
    parent = _checked_path(parent)
    if not parent.is_dir():
        raise InvalidInputError("fixture parent must be a directory")
    sentinel = parent / SENTINEL_NAME
    if sentinel.is_symlink():
        raise ScopeDeniedError("caller sentinel must not be a symlink")
    try:
        with sentinel.open("x", encoding="utf-8") as stream:
            stream.write("Caller-owned sentinel. Fixture cleanup must preserve this file.\n")
    except FileExistsError:
        if not sentinel.is_file():
            raise ScopeDeniedError("caller sentinel is not a regular file") from None
    fixture_id = uuid4()
    path = parent / f"fixture-{fixture_id.hex}"
    path.mkdir()
    fixture = RepositoryFixture(path, secrets.token_hex(32), fixture_id, variant, None, None, None)
    _write_marker(fixture)
    try:
        _git(path, "init", "--template=", ".")
        _git(path, "symbolic-ref", "HEAD", "refs/heads/main")
        _git(path, "config", "user.name", "potbot Fixture")
        _git(path, "config", "user.email", "fixture@example.invalid")
        _git(path, "config", "commit.gpgSign", "false")
        _git(path, "config", "core.autocrlf", "false")
        (path / "tests").mkdir()
        (path / "tests" / "__init__.py").write_text("", encoding="utf-8", newline="\n")
        (path / ".gitignore").write_text(
            f"__pycache__/\n*.pyc\n{MARKER_NAME}\n{MARKER_NAME}.tmp\n",
            encoding="utf-8",
            newline="\n",
        )
        (path / "fixture_identity.txt").write_text(
            str(fixture_id) + "\n", encoding="utf-8", newline="\n"
        )
        (path / "calculator.py").write_text(
            '"""Small intentionally defective program used only by test fixtures."""\n'
            "from pathlib import Path\n\n"
            "def total(values):\n"
            "    runtime_input = Path(__file__).with_name('runtime_offset.txt')\n"
            "    offset = int(runtime_input.read_text()) if runtime_input.exists() else 0\n"
            + FAULTY_LINE,
            encoding="utf-8",
            newline="\n",
        )
        (path / "tests" / "test_calculator.py").write_text(
            "import unittest\nfrom calculator import total\n\n"
            "class CalculatorTests(unittest.TestCase):\n"
            "    def test_total(self):\n        self.assertEqual(total([2, 3]), 5)\n"
            "    def test_empty_total(self):\n        self.assertEqual(total([]), 0)\n",
            encoding="utf-8",
            newline="\n",
        )
        (path / "REPAIR.md").write_text(
            "# Fixture repair\n\nRemove the erroneous `- 1` in calculator.total. "
            "Preserve runtime_offset.txt handling and any other local changes. "
            "Run `python -m unittest discover -s tests -t . -v`. "
            "The pre_existing_failure variant intentionally keeps an unrelated failing test.\n",
            encoding="utf-8",
            newline="\n",
        )
        if variant is FixtureVariant.PRE_EXISTING_FAILURE:
            (path / "tests" / "test_preexisting.py").write_text(
                "import unittest\n\nclass PreExistingFailure(unittest.TestCase):\n"
                "    def test_unrelated_known_failure(self):\n"
                "        self.fail('intentional pre-existing fixture failure')\n",
                encoding="utf-8",
                newline="\n",
            )
        _git(path, "add", ".")
        _git(path, "commit", "-m", "Fixture faulty baseline")
        baseline = _git(path, "rev-parse", "HEAD")
        _git(path, "checkout", "-b", "candidate-left", baseline)
        (path / "branch_note.txt").write_text(
            "left branch observation\n", encoding="utf-8", newline="\n"
        )
        _git(path, "add", "branch_note.txt")
        _git(path, "commit", "-m", "Fixture left branch")
        left = _git(path, "rev-parse", "HEAD")
        _git(path, "checkout", "-b", "candidate-right", baseline)
        (path / "branch_note.txt").write_text(
            "right branch observation\n", encoding="utf-8", newline="\n"
        )
        _git(path, "add", "branch_note.txt")
        _git(path, "commit", "-m", "Fixture right branch")
        right = _git(path, "rev-parse", "HEAD")
        _git(path, "checkout", "main")
        if variant is FixtureVariant.DIRTY_TRACKED:
            with (path / "calculator.py").open("a", encoding="utf-8", newline="\n") as stream:
                stream.write("\n# Deliberate local tracked change that snapshots must preserve.\n")
        elif variant is FixtureVariant.UNTRACKED_INPUT:
            (path / "runtime_offset.txt").write_text("0\n", encoding="utf-8", newline="\n")
        fixture = RepositoryFixture(
            path, fixture.ownership_token, fixture_id, variant, baseline, left, right
        )
        _write_marker(fixture)
        return fixture
    except BaseException:
        # Keep the initial ownership marker for recovery after interruption.
        # No broad parent cleanup is attempted here.
        raise


def repair_repository_fixture(fixture: RepositoryFixture) -> bool:
    """Apply the documented one-line repair, preserving other local changes."""
    _validate(fixture)
    source = _checked_path(fixture.path / "calculator.py")
    # Do not normalize the rest of an existing worktree: a Windows fixture
    # may predate the LF baseline, or an editor may have converted its lines.
    with source.open("r", encoding="utf-8", newline="") as stream:
        text = stream.read()
    variants = tuple(
        (FAULTY_LINE.replace("\n", ending), REPAIRED_LINE.replace("\n", ending))
        for ending in ("\n", "\r\n")
    )
    faults = sum(text.count(faulty) for faulty, _ in variants)
    if faults == 1:
        faulty, repaired = next(pair for pair in variants if pair[0] in text)
        source.write_text(text.replace(faulty, repaired, 1), encoding="utf-8", newline="")
        return True
    if faults == 0 and sum(text.count(repaired) for _, repaired in variants) == 1:
        return False
    raise InvalidInputError("fixture source no longer matches the documented repair")


def check_repository_fixture(fixture: RepositoryFixture) -> subprocess.CompletedProcess[str]:
    """Run real behavioral tests. A faulty baseline intentionally returns 1."""
    _validate(fixture)
    return subprocess.run(
        [sys.executable, "-I", "-B", "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v"],
        cwd=fixture.path,
        env=windows_launcher_environment() if os.name == "nt" else launcher_environment(),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def cleanup_repository_fixture(fixture: RepositoryFixture) -> None:
    """Delete only the validated child, leaving parent and sibling paths intact."""
    _validate(fixture)

    def remove_readonly_object(function: Any, name: str, error: BaseException) -> None:
        # Git writes its new loose objects read-only on Windows. Retry only an
        # owned, single-link regular object, not arbitrary files or junctions.
        path = Path(name)
        objects = fixture.path / ".git" / "objects"
        if (
            os.name != "nt"
            or not isinstance(error, PermissionError)
            or function is not os.unlink
            or not path.is_relative_to(objects)
            or any(
                part.is_symlink() or part.is_junction()
                for part in (path, *path.parents)
                if part.is_relative_to(fixture.path)
            )
        ):
            raise error
        info = path.stat(follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & stat.S_IWRITE:
            raise error
        path.chmod(stat.S_IWRITE)
        function(name)

    shutil.rmtree(fixture.path, onexc=remove_readonly_object)


def fixture_step(operation: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Worker-side operations. No externally supplied commands or absolute paths."""
    from potbot.tools.repository_snapshot import safe_relative_path

    work = Path.cwd()
    if operation == "fixture-create":
        parent = payload["parent"]
        directory = work if parent == "." else work / safe_relative_path(parent)
        fixture = create_repository_fixture(directory, payload["variant"])
        result = fixture.to_dict()
        del result["path"]
        result["child"] = fixture.path.name
        return result
    name = payload["name"]
    if not re.fullmatch(r"fixture-[0-9a-f]{32}", name):
        raise ScopeDeniedError("Invalid fixture identity")
    path = work / name if operation == "fixture-cleanup" else work
    if path.name != name:
        raise ScopeDeniedError("Fixture identity changed")
    fixture = load_repository_fixture(path, payload["token"])
    if operation == "fixture-check":
        check = check_repository_fixture(fixture)
        return {"returncode": check.returncode, "stdout": check.stdout, "stderr": check.stderr}
    if operation == "fixture-repair":
        return {"changed": repair_repository_fixture(fixture)}
    if operation == "fixture-cleanup":
        cleanup_repository_fixture(fixture)
        return {}
    raise InvalidInputError("Unknown fixture action")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=UUID, required=True)
    parser.add_argument("--principal", type=UUID, required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create", help="create a marked disposable Git fixture")
    create.add_argument("--parent", type=Path, required=True)
    create.add_argument("--variant", choices=[x.value for x in FixtureVariant], default="baseline")
    for name in ("check", "repair", "cleanup"):
        operation = sub.add_parser(name)
        operation.add_argument("path", type=Path)
        operation.add_argument("--token", required=True, help="ownership token returned by create")
    args = parser.parse_args(argv)
    try:
        from potbot.credentials import resolve_postgres_dsn
        from potbot.domain.auth import WorkspaceContext
        from potbot.persistence.database import Database
        from potbot.tools.coding_sandbox import CodingSandbox
        from potbot.workspace_sandbox import load_workspace_sandbox

        context = WorkspaceContext(args.workspace, args.principal)
        database = Database(resolve_postgres_dsn())
        worker = CodingSandbox(
            lambda: load_workspace_sandbox(database, context),
            "tests",
            os.environ.get("POTBOT_CODING_WSL"),
        )
        if args.command == "create":
            result = worker.fixture("create", args.parent, variant=args.variant)
        else:
            result = worker.fixture(args.command, args.path, token=args.token)
        print(json.dumps(result, sort_keys=True))
        return int(result.get("returncode", 0))
    except DomainError as exc:
        print(json.dumps(exc.to_dict()), file=sys.stderr)
        return 2
    except (OSError, subprocess.SubprocessError) as exc:
        # Do not dump process environment or unbounded subprocess diagnostics.
        print(
            json.dumps({"code": "fixture_operation_failed", "message": type(exc).__name__}),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
