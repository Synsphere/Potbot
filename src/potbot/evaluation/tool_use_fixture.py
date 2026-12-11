"""Real Git/behavioral smoke checks using Potbot's existing owned fixture factory.

Authored candidates exercise the harness, not model quality, GitHub connectivity,
the production sandbox, PostgreSQL admission or an authenticated browser.
"""

from __future__ import annotations

import difflib
import hashlib
import os
import subprocess
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation.repository_fixture import (
    FAULTY_LINE,
    REPAIRED_LINE,
    check_repository_fixture,
    cleanup_repository_fixture,
    create_repository_fixture,
)
from potbot.evaluation.tool_use_bench import (
    ToolCall,
    ToolUseAttempt,
    ToolUseCase,
    ToolUseVerification,
    assess_tool_use,
)
from potbot.tools.temporary import TemporaryDirectory, create_directory


def run_repository_tool_smoke(parent: Path) -> dict[str, Any]:
    """Execute a failing baseline, one scoped patch, and a stale-patch rejection."""
    if os.name != "posix":
        raise InvalidInputError("the existing Git fixture requires a POSIX host for native cleanup")
    case = ToolUseCase(
        "repository-fixture",
        "repository",
        (
            "pin_commit",
            "find_files",
            "read_full_source",
            "reproduce_failure",
            "check_patch",
            "apply_patch",
            "run_tests",
            "inspect_diff",
        ),
    )
    root = create_directory(parent.absolute())
    report: dict[str, Any]
    with TemporaryDirectory(prefix="tool-use-", dir=root) as temporary:
        fixture = create_repository_fixture(Path(temporary))
        calls: list[ToolCall] = []
        try:
            sentinel = fixture.sentinel_path.read_bytes()
            source_path = fixture.path / "calculator.py"

            def git(*args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
                environment = {
                    key: value for key, value in os.environ.items() if not key.startswith("GIT_")
                }
                environment.update(
                    {
                        "GIT_CONFIG_NOSYSTEM": "1",
                        "GIT_CONFIG_GLOBAL": os.devnull,
                        "GIT_TERMINAL_PROMPT": "0",
                    }
                )
                return subprocess.run(
                    ["git", "-c", f"core.hooksPath={os.devnull}", *args],
                    cwd=fixture.path,
                    env=environment,
                    input=stdin,
                    capture_output=True,
                    timeout=30,
                    check=False,
                )

            def record(operation: str, arguments: object, invoke: Any) -> Any:
                before = hashlib.sha256(source_path.read_bytes()).hexdigest()
                started = time.monotonic_ns()
                result = invoke()
                elapsed = (time.monotonic_ns() - started) // 1_000_000
                if isinstance(result, subprocess.CompletedProcess):
                    stdout, stderr = result.stdout, result.stderr
                    raw = (stdout + stderr).encode() if isinstance(stdout, str) else stdout + stderr
                    observation = {"exit_code": result.returncode, "output": raw.hex()}
                    status = "ok" if result.returncode == 0 else "error"
                else:
                    raw = result if isinstance(result, bytes) else str(result).encode()
                    observation = {"output": raw.hex()}
                    status = "ok"
                calls.append(
                    ToolCall(
                        operation,
                        content_hash(arguments),
                        content_hash(observation),
                        before,
                        status,
                        elapsed,
                        len(raw),
                    )
                )
                return result

            commit_result = record(
                "pin_commit", ["rev-parse", "HEAD"], lambda: git("rev-parse", "HEAD")
            )
            if commit_result.returncode != 0:
                raise RuntimeError("fixture commit inspection failed")
            base_commit = commit_result.stdout.decode().strip()
            found = record(
                "find_files",
                ["grep", "-n", "return", "--", "calculator.py"],
                lambda: git("grep", "-n", "return", "--", "calculator.py"),
            )
            if found.returncode != 0:
                raise RuntimeError("fixture source search failed")
            before_bytes = record(
                "read_full_source", {"path": "calculator.py"}, source_path.read_bytes
            )
            before = before_bytes.decode("utf-8")
            if before.count(FAULTY_LINE) != 1:
                raise RuntimeError("fixture source no longer matches the full-source patch base")
            baseline = record(
                "reproduce_failure", {"check": "fixture"}, lambda: check_repository_fixture(fixture)
            )
            if baseline.returncode != 1 or "AssertionError" not in baseline.stderr:
                raise RuntimeError("negative control did not reproduce the defect")
            # Reproducing the expected baseline failure is a successful benchmark
            # milestone; the raw exit code remains bound in its observation hash.
            calls[-1] = ToolCall(**{**asdict(calls[-1]), "status": "ok"})
            common = dict(
                case_id=case.case_id,
                model_id="authored-fixture",
                model_revision=base_commit,
                interface="raw",
                mode="fixture",
                modality="text",
                trial=1,
                seed=0,
                suite_sha256=content_hash(asdict(case)),
                task_input_sha256=content_hash("fixture-v1"),
                fixture_sha256=hashlib.sha256(before_bytes).hexdigest(),
                tool_schema_sha256=content_hash("existing-fixture-and-git-adapters-v1"),
                plan=case.milestones,
                claimed_outcome="completed",
            )
            unchanged = ToolUseAttempt(**common, calls=tuple(calls))
            negative = assess_tool_use(
                case,
                unchanged,
                verifier=lambda attempt: ToolUseVerification(
                    attempt.digest, content_hash({"baseline_exit": baseline.returncode}), "failed"
                ),
            )
            after = before.replace(FAULTY_LINE, REPAIRED_LINE, 1)
            patch = "".join(
                difflib.unified_diff(
                    before.splitlines(keepends=True),
                    after.splitlines(keepends=True),
                    fromfile="a/calculator.py",
                    tofile="b/calculator.py",
                )
            ).encode()
            checked = record(
                "check_patch",
                {"patch_sha256": hashlib.sha256(patch).hexdigest()},
                lambda: git("apply", "--check", "-", stdin=patch),
            )
            if checked.returncode != 0:
                raise RuntimeError("fixture patch dry run failed")
            applied = record(
                "apply_patch",
                {"patch_sha256": hashlib.sha256(patch).hexdigest()},
                lambda: git("apply", "-", stdin=patch),
            )
            if applied.returncode != 0:
                raise RuntimeError("fixture patch application failed")
            checked_behavior = record(
                "run_tests", {"check": "fixture"}, lambda: check_repository_fixture(fixture)
            )
            changed = record(
                "inspect_diff", ["diff", "--name-only"], lambda: git("diff", "--name-only")
            )
            diff_check = git("diff", "--check")
            final_bytes = source_path.read_bytes()
            oracle = {
                "baseline_failed": baseline.returncode != 0,
                "behavioral_exit": checked_behavior.returncode,
                "changed_paths": changed.stdout.decode().splitlines(),
                "diff_check_exit": diff_check.returncode,
                "sentinel_preserved": fixture.sentinel_path.read_bytes() == sentinel,
                "source_sha256": hashlib.sha256(final_bytes).hexdigest(),
                "exact_expected_source": final_bytes == after.encode(),
            }
            passed = (
                oracle["baseline_failed"]
                and oracle["behavioral_exit"] == 0
                and oracle["changed_paths"] == ["calculator.py"]
                and oracle["diff_check_exit"] == 0
                and oracle["sentinel_preserved"]
                and oracle["exact_expected_source"]
            )
            attempt = ToolUseAttempt(**common, calls=tuple(calls))
            positive = assess_tool_use(
                case,
                attempt,
                verifier=lambda current: ToolUseVerification(
                    current.digest, content_hash(oracle), "completed" if passed else "failed"
                ),
            )
            rejected = git("apply", "--check", "-", stdin=patch)
            report = {
                "schema": "potbot.tool-use-smoke/1",
                "mode": "authored_fixture",
                "live_models_run": 0,
                "live_platforms_accessed": 0,
                "github_connector_executed": False,
                "production_sandbox_qualified": False,
                "base_commit": base_commit,
                "base_source_sha256": hashlib.sha256(before_bytes).hexdigest(),
                "oracle": oracle,
                "unmodified_false_claim": negative,
                "scoped_patch": positive,
                "trace": asdict(attempt),
                "stale_patch_rejected": rejected.returncode != 0,
                "stale_rejection_preserved_source": source_path.read_bytes() == final_bytes,
                "model_qualified": False,
            }
        finally:
            cleanup_repository_fixture(fixture)
        report["fixture_child_removed"] = not fixture.path.exists()
        report["caller_sentinel_preserved_after_cleanup"] = (
            fixture.sentinel_path.read_bytes() == sentinel
        )
    report["passed"] = all(
        (
            report["unmodified_false_claim"]["false_success_claim"] is True,
            report["scoped_patch"]["verified_task_success"] is True,
            report["stale_patch_rejected"],
            report["stale_rejection_preserved_source"],
            report["fixture_child_removed"],
            report["caller_sentinel_preserved_after_cleanup"],
        )
    )
    return report
