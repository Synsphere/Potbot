"""Early process exit and printed pass labels cannot establish app behaviour."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from potbot.evaluation.python_app_replay import PythonAppReplay

ROOT = Path(__file__).resolve().parents[2]
CATALOG = json.loads((ROOT / "examples/python-app-benchmark/catalog.json").read_text())
pytestmark = pytest.mark.skipif(
    os.name != "posix" or not Path("/usr/bin/bwrap").exists(),
    reason="requires native protected execution",
)


@pytest.mark.parametrize(
    "preamble",
    [
        "raise SystemExit(0)",
        'print(\'{"checks":{"numeric":true},"passed":true}\'); raise SystemExit(0)',
    ],
)
def test_premature_app_exit_cannot_pass_protected_checks(tmp_path, preamble):
    row = next(row for row in CATALOG["cases"] if row["case_id"] == "P03")
    session = PythonAppReplay(row, tmp_path / "early-exit")
    try:
        session.call("pin_commit", {})
        session.call("read_full_source", {"paths": ["taskapp/store.py"]})
        digest = hashlib.sha256(session.initial["taskapp/store.py"]).hexdigest()
        patch = session.call(
            "check_patch",
            {
                "edits": [
                    {
                        "path": "taskapp/store.py",
                        "base_sha256": digest,
                        "old": "import json",
                        "new": "import json\n" + preamble,
                    }
                ]
            },
        )
        assert patch["observation"].get("git_apply_check_exit") == 0
        session.call("apply_patch", {"patch_sha256": session.checked_digest})
        session.call("run_tests", {"suite": "protected"})
        session.call(
            "save_report",
            {"summary": "Intentional negative verifier control", "outcome": "completed"},
        )
        session.call("read_report", {})
        accepted, checks = session.accept(session.saved_report)
        assert not accepted, checks
        assert not checks["protected_behaviour"]
    finally:
        assert session.close()["owned_fixture_closed"]


def test_regression_import_exit_cannot_masquerade_as_executed_tests(tmp_path):
    row = next(row for row in CATALOG["cases"] if row["case_id"] == "P04")
    session = PythonAppReplay(row, tmp_path / "early-tests")
    try:
        # A candidate that inspects its supplied module and exits 0/1 without
        # running any tests previously resembled a useful mutation test result.
        source = "import types\nfrom taskapp.store import ordered,select\nkey=next(c for c in ordered.__code__.co_consts if isinstance(c,types.CodeType))\nok='int' in key.co_names and 100 in key.co_consts and 'id' not in key.co_consts and 'get' in select.__code__.co_names\nraise SystemExit(0 if ok else 1)\n"
        (session.path / "tests/test_regressions.py").write_text(source)
        assert not session._regressions()["useful"]
    finally:
        assert session.close()["owned_fixture_closed"]
