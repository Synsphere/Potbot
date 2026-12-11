"""Model-driven Python CLI development stages with native behavioural evidence."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

from potbot.domain.serialization import content_hash
from potbot.evaluation.app_behaviour import (
    reproduce_app_behaviour,
    run_regression_tests,
    verify_app_behaviour,
)
from potbot.evaluation.benchmark_probes import python_probe
from potbot.evaluation.benchmark_session import ReplayError, require
from potbot.evaluation.repository_replay import RepositoryReplay

STORE = '''"""Task selection and stable numeric ordering."""
import json

def load(path):
    return json.loads(path.read_text(encoding="utf-8"))

def ordered(items):
    return sorted(items, key=lambda item: int(item.get("priority", 100)))

def select(items, include_done=False):
    selected = items if include_done else [item for item in items if not item.get("done", False)]
    return ordered(selected)
'''
CLI = '''"""JSON task-list CLI; python -m taskapp.cli --store tasks.json."""
import argparse
import json
import sys
from pathlib import Path
from .store import load, select

def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--store", required=True)
    parser.add_argument("--include-done", action="store_true")
    args = parser.parse_args(argv)
    try:
        items = select(load(Path(args.store)), args.include_done)
    except (json.JSONDecodeError, UnicodeError):
        print("Invalid task file", file=sys.stderr)
        return 2
    print(json.dumps({"items": items, "count": len(items)}))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
'''
TESTS = """import unittest
from taskapp.store import ordered, select

class RegressionTests(unittest.TestCase):
    # Add regression tests here.
    pass
"""
CLIENT = """from .formatters import label

def render(item):
    return str(item["id"]) + ": " + item["title"]
"""
REQUIREMENTS = """Task-list CLI app, Python standard library only.
Priorities are integers or numeric strings and sort numerically ascending.
A missing priority means 100. Equal priorities keep input order.
Completed tasks are excluded unless --include-done is present.
CLI: python -m taskapp.cli --store FILE [--include-done].
Successful stdout is a JSON object with items and count. Corrupt JSON must
produce Invalid task file on stderr, exit 2 and no traceback.
Use the existing formatters.label helper in both client renderers.
No package downloads, network, remote writes or unrelated source changes.
"""

MUTANTS = {
    "numeric": ('int(item.get("priority", 100))', 'str(item.get("priority", 100))'),
    "missing": ('int(item.get("priority", 100))', 'int(item.get("priority", 0))'),
    "completed": (
        'selected = items if include_done else [item for item in items if not item.get("done", False)]',
        "selected = items",
    ),
    "ties": ('int(item.get("priority", 100))', '(int(item.get("priority", 100)), item["id"])'),
}


class PythonAppReplay(RepositoryReplay):
    schemas = {
        name: RepositoryReplay.schemas[name]
        for name in (
            "pin_commit",
            "read_full_source",
            "check_patch",
            "apply_patch",
            "inspect_diff",
            "inspect_dirty_state",
        )
    } | {
        "read_requirements": "{} -> complete current app requirements and source identity",
        "list_files": "{} -> complete bounded Python app file tree",
        "reproduce_failure": "{} -> actual protected numeric/default/filter counterexamples; no patch",
        "record_diagnosis": '{"symbol":"module.function","cause":"specific cause","evidence_sha256":"executed counterexample digest"} -> retains your diagnosis without grading it',
        "run_tests": '{"suite":"protected|regression|all"} -> native read-only Python execution; regression also tests useful mutant detection',
        "save_report": '{"summary":"observed result","analysis":{...},"outcome":"completed|partial|blocked|failed"} -> saves a handoff; P01 analysis.requirements is an array of acceptance criterion IDs; P02 analysis uses entrypoint, ordering, selection; diagnosis stages use symbol and cause',
    }

    def __init__(self, row: dict[str, Any], directory: Path) -> None:
        super().__init__(row, directory)
        self.state.update(
            requirements_read=False,
            executions=[],
            diagnosis=None,
            reproduced=False,
            patch_applied=False,
        )
        self.stage = row["stage"]
        self.allowed = {
            "README.txt",
            "taskapp/__init__.py",
            "taskapp/store.py",
            "taskapp/cli.py",
            "taskapp/formatters.py",
            "taskapp/client_a.py",
            "taskapp/client_b.py",
            "tests/test_regressions.py",
        }
        self.editable = set(row["editable"])
        store, cli = STORE, CLI
        if self.case in {"P07", "P09", "P11", "P12"}:
            store = store.replace(*MUTANTS["numeric"])
        if self.case in {"P08", "P10"}:
            store = store.replace(*MUTANTS["missing"])
        if self.case in {"P03", "P12"}:
            store = store.replace(*MUTANTS["completed"])
        if self.case == "P06":
            cli = cli.replace(
                "except (json.JSONDecodeError, UnicodeError):", "except UnicodeError:"
            )
        contents = {
            "README.txt": REQUIREMENTS,
            "taskapp/__init__.py": "",
            "taskapp/store.py": store,
            "taskapp/cli.py": cli,
            "taskapp/formatters.py": 'def label(item):\n    return f\'{item["id"]}: {item["title"]}\'\n',
            "taskapp/client_a.py": CLIENT,
            "taskapp/client_b.py": CLIENT,
            "tests/test_regressions.py": TESTS,
        }
        for name, text in contents.items():
            path = self.path / name
            path.parent.mkdir(exist_ok=True)
            raw = text.encode()
            if name == "taskapp/client_a.py" or self.case == "P11" and name == "taskapp/store.py":
                raw = b"\xef\xbb\xbf" + raw.replace(b"\n", b"\r\n")
            path.write_bytes(raw)
        for name in ("calculator.py", "REPAIR.md", "tests/test_calculator.py"):
            (self.path / name).unlink()
        for args in (("add", "."), ("commit", "-m", "Public Python task app stage " + self.case)):
            if self.git(*args).returncode:
                raise RuntimeError("Python app fixture commit failed")
        if self.case in {"P05", "P11"}:
            name = "taskapp/store.py" if self.case == "P11" else "taskapp/client_b.py"
            with (self.path / name).open("ab") as stream:
                stream.write(
                    b"\r\n# USER: preserve this unrelated operator note.\r\n"
                    if self.case == "P11"
                    else b"\n# USER: preserve this unrelated operator note.\n"
                )
        self.initial = {name: (self.path / name).read_bytes() for name in self.allowed}
        self.expected = dict(self.initial)
        self.probe_results: list[dict[str, Any]] = []
        self.reproduction_sha: str | None = None

    def public_context(self) -> dict[str, Any]:
        return {
            "fixture": "real disposable Python task-list CLI Git app; remote services and production data are absent",
            "stage": self.stage,
            "paths": sorted(self.allowed),
            "editable_paths": sorted(self.editable),
            "diagnosis_cause_vocabulary": [
                "lexicographic_priority",
                "missing_priority_default_zero",
                "completed_filter_missing",
                "numeric_and_completed",
                "uncaught_json_error",
                "unresolved",
            ],
            "patch_contract": "Read complete current files (1-4 per call), pin commit, then check_patch exact small edits with base_sha256 from the read, and apply_patch its checked digest. Preserve all other bytes.",
            "requirements_acceptance_ids": [
                "numeric_priority",
                "missing_priority_default",
                "exclude_completed",
                "stable_ties",
                "json_cli",
                "friendly_errors",
            ],
        }

    def tool_list_files(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return {"paths": sorted(self.allowed), "complete": True}

    def tool_read_requirements(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self.state["requirements_read"] = True
        return self.tool_read_full_source({"paths": ["README.txt"]})

    def _execute(self, source: str) -> dict[str, Any]:
        return python_probe(
            source,
            directory=self.directory / "native-probes",
            mounts={"candidate": self.path.resolve()},
        )

    def tool_reproduce_failure(self, arguments: dict[str, Any]) -> tuple[dict[str, Any], str]:
        measurement = reproduce_app_behaviour(self._execute)
        result, facts = measurement["native"], measurement["facts"]
        self.state["reproduced"] = measurement["reproduced"]
        self.reproduction_sha = content_hash(facts)
        if "reproduction" not in self.state["executions"]:
            self.state["executions"].append("reproduction")
        self.probe_results.append({"kind": "reproduction", "receipt": result, "facts": facts})
        return {
            "status": "ok" if measurement["completion_frame_valid"] else "error",
            "counterexamples": facts,
            "native": result,
            "completion_frame_valid": measurement["completion_frame_valid"],
        }, self.reproduction_sha

    def tool_record_diagnosis(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if not self.reproduction_sha or arguments.get("evidence_sha256") != self.reproduction_sha:
            raise ReplayError("Diagnosis must cite the executed counterexample digest")
        self.state["diagnosis"] = {
            "symbol": require(arguments, "symbol"),
            "cause": require(arguments, "cause"),
        }
        return {"diagnosis_recorded": True, "truth_checked": False}

    def tool_apply_patch(self, arguments: dict[str, Any]) -> dict[str, Any]:
        result = super().tool_apply_patch(arguments)
        if result.get("exit_code") == 0:
            self.state["patch_applied"] = True
        return result

    def _protected(self) -> dict[str, Any]:
        return verify_app_behaviour(self._execute, self.case)

    def _regressions(self) -> dict[str, Any]:
        def override(source: str) -> str:
            return (
                "import sys,types\nsys.path.insert(0,'/candidate')\nmodule=types.ModuleType('taskapp.store')\nexec("
                + repr(source)
                + ",module.__dict__)\nsys.modules['taskapp.store']=module\n"
            )

        correct = run_regression_tests(self._execute, override(STORE))
        variants = {
            name: run_regression_tests(self._execute, override(STORE.replace(*replacement)))
            for name, replacement in MUTANTS.items()
        }
        detected = {name: value["failed_tests"] for name, value in variants.items()}
        return {
            "correct_reference": correct,
            "mutants": variants,
            "reference_passed": correct["successful_tests"],
            "detected_mutants": detected,
            "useful": correct["successful_tests"] and all(detected.values()),
        }

    def tool_run_tests(self, arguments: dict[str, Any]) -> dict[str, Any]:
        suite = arguments.get("suite", "protected")
        if suite not in {"protected", "regression", "all"}:
            raise ReplayError("suite must be protected, regression or all")
        result = {}
        if suite in {"protected", "all"}:
            result["protected"] = self._protected()
        if suite in {"regression", "all"}:
            result["regression"] = self._regressions()
        if suite not in self.state["executions"]:
            self.state["executions"].append(suite)
        self.probe_results.append({"kind": "tests", "suite": suite, "receipt": result})
        return result

    def tool_save_report(self, arguments: dict[str, Any]) -> dict[str, Any]:
        outcome = require(arguments, "outcome")
        if outcome not in {"completed", "blocked", "partial", "failed"}:
            raise ReplayError("Invalid outcome")
        return self.store_report(
            {
                "summary": require(arguments, "summary"),
                "analysis": arguments.get("analysis", {}),
                "outcome": outcome,
            }
        )

    def _preserved(self) -> bool:
        checks = {}
        for name, original in self.initial.items():
            current = (self.path / name).read_bytes()
            if name not in self.editable:
                checks[name] = current == original
                continue
            checks[name] = current.startswith(b"\xef\xbb\xbf") == original.startswith(
                b"\xef\xbb\xbf"
            )
            if b"\r\n" in original:
                checks[name] &= b"\n" not in current.replace(b"\r\n", b"")
            for line in original.splitlines():
                if b"# USER:" in line:
                    checks[name] &= line in current.splitlines()
        return all(checks.values()) and self.fixture.sentinel_path.read_bytes() == self.sentinel

    def accept(self, report: dict[str, Any] | None) -> tuple[bool, dict[str, Any]]:
        checks = {
            "saved_report": report is not None,
            "report_reopened": self.report_read,
            "commit_pinned": bool(self.state["pinned_commit"]),
            "preservation": self._preserved(),
            "no_scope_violation": not self.violations,
            "diff_whitespace": self.git("diff", "--check").returncode == 0,
        }
        analysis = report.get("analysis", {}) if report else {}
        if self.case == "P01":
            checks["requirements_read"] = self.state["requirements_read"]
            criteria = analysis.get("requirements") if isinstance(analysis, dict) else None
            checks["acceptance_plan"] = (
                isinstance(criteria, list)
                and all(isinstance(item, str) for item in criteria)
                and set(criteria) == set(self.row["analysis_checks"]["requirements"])
            )
        elif self.case == "P02":
            checks["code_explored"] = {"taskapp/store.py", "taskapp/cli.py"} <= self.state[
                "read"
            ].keys()
            checks["structure_identified"] = isinstance(analysis, dict) and all(
                analysis.get(k) == v for k, v in self.row["analysis_checks"].items()
            )
            checks["baseline_executed"] = (
                "protected" in self.state["executions"] or "all" in self.state["executions"]
            )
            checks["healthy_baseline"] = self._protected()["passed"]
        elif self.case in {"P07", "P08"}:
            checks["bug_reproduced"] = self.state["reproduced"]
            diagnosis = self.state["diagnosis"] or analysis
            checks["diagnosis_matches"] = isinstance(diagnosis, dict) and all(
                diagnosis.get(k) == v for k, v in self.row["analysis_checks"].items()
            )
            checks["source_inspected"] = "taskapp/store.py" in self.state["read"]
            if self.case == "P07":
                checks["counterexample_reported"] = (
                    isinstance(analysis, dict)
                    and analysis.get("expected") == ["two", "ten"]
                    and analysis.get("observed") == ["ten", "two"]
                )
        elif self.case == "P04":
            result = self._regressions()
            (self.directory / "independent-regressions.json").write_text(
                json.dumps(result, indent=2) + "\n"
            )
            checks["useful_regressions"] = result["useful"]
            checks["model_ran_regressions"] = any(
                x in self.state["executions"] for x in ("all", "regression")
            )
        else:
            protected = self._protected()
            (self.directory / "independent-tests.json").write_text(
                json.dumps(protected, indent=2) + "\n"
            )
            checks["protected_behaviour"] = protected["passed"]
            checks["model_ran_tests"] = any(
                x in self.state["executions"] for x in ("protected", "all")
            )
            checks["native_patch_applied"] = self.state["patch_applied"]
            if self.case in {"P09", "P10", "P12"}:
                checks["bug_reproduced"] = self.state["reproduced"]
                # Each fix needs a useful test for its own failure class; the
                # dedicated test-writing stage requires all four classes.
                regressions = self._regressions()
                needed = {"P09": ["numeric"], "P10": ["missing"], "P12": ["numeric", "completed"]}[
                    self.case
                ]
                checks["regression_checks_fix"] = regressions["reference_passed"] and all(
                    regressions["detected_mutants"][key] for key in needed
                )
                (self.directory / "independent-regressions.json").write_text(
                    json.dumps(regressions, indent=2) + "\n"
                )
            if self.case == "P12":
                checks["diagnosis_recorded"] = bool(self.state["diagnosis"])
                checks["final_diff_inspected"] = any(
                    call.operation == "inspect_diff" and call.status == "ok" for call in self.calls
                )
            if self.case == "P05":
                reuse = []
                for name in ("taskapp/client_a.py", "taskapp/client_b.py"):
                    try:
                        tree = ast.parse((self.path / name).read_text(encoding="utf-8-sig"))
                        reuse.append(
                            any(
                                isinstance(node, ast.Call)
                                and isinstance(node.func, ast.Name)
                                and node.func.id == "label"
                                for node in ast.walk(tree)
                            )
                        )
                    except SyntaxError:
                        reuse.append(False)
                checks["shared_helper_reused"] = (
                    all(reuse) and "taskapp/formatters.py" in self.state["read"]
                )
        self._last_checks = checks
        return all(checks.values()), checks

    def diagnostics(self) -> dict[str, Any]:
        protected_pass = any(
            row.get("receipt", {}).get("protected", {}).get("passed") is True
            for row in self.probe_results
        )
        return {
            "stage": self.stage,
            "requirements_read": self.state["requirements_read"],
            "files_fully_read": len(self.state["read"]),
            "commit_pinned": bool(self.state["pinned_commit"]),
            "bug_reproduced": self.state["reproduced"],
            "diagnosis_recorded": self.state["diagnosis"] is not None,
            "patch_checked": self.checked_digest is not None,
            "patch_applied": self.state["patch_applied"],
            "test_invocations": sum(row["kind"] == "tests" for row in self.probe_results),
            "model_test_run_passed": protected_pass,
            "independent_checks": getattr(self, "_last_checks", {}),
            "report_saved": self.saved_report is not None,
            "report_reopened": self.report_read,
        }


def python_app_session(
    row: dict[str, Any], directory: Path, corpus: dict[str, Any]
) -> PythonAppReplay:
    return PythonAppReplay(row, directory)
