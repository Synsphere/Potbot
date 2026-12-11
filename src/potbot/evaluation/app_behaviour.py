"""Keep app expectations in the controller, outside candidate Python execution."""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import Callable
from typing import Any


def verify_app_behaviour(execute: Callable[[str], dict[str, Any]], case_id: str) -> dict[str, Any]:
    # Semantic test inputs match across paired interfaces. A fresh completion
    # marker detects premature exit; it is not an authentication mechanism.
    stem = hashlib.sha256(("app-inputs:" + case_id).encode()).hexdigest()[:8]
    nonce = secrets.token_hex(12)

    def item_id(name: str) -> str:
        return stem + "-" + name

    numeric = [{"id": item_id("ten"), "priority": "10"}, {"id": item_id("two"), "priority": "2"}]
    missing = [{"id": item_id("none")}, {"id": item_id("normal"), "priority": 3}]
    completed = [{"id": item_id("done"), "done": True}, {"id": item_id("open")}]
    ties = [{"id": item_id("z"), "priority": 2}, {"id": item_id("a"), "priority": 2}]
    negative = [{"id": item_id("zero"), "priority": 0}, {"id": item_id("neg"), "priority": "-3"}]
    render_item = {"id": int(stem[:4], 16), "title": "Task " + stem}
    inputs = {
        "calls": [
            ["numeric", "ordered", numeric, False],
            ["missing", "ordered", missing, False],
            ["completed", "select", completed, False],
            ["include_done", "select", completed, True],
            ["ties", "ordered", ties, False],
            ["empty", "select", [], False],
            ["negative", "ordered", negative, False],
        ],
        "render": render_item,
        "cli_items": [*numeric, completed[0]],
    }
    expected = {
        "numeric": [item_id("two"), item_id("ten")],
        "missing": [item_id("normal"), item_id("none")],
        "completed": [item_id("open")],
        "include_done": [item_id("done"), item_id("open")],
        "ties": [item_id("z"), item_id("a")],
        "empty": [],
        "negative": [item_id("neg"), item_id("zero")],
        "renderers": [f"{render_item['id']}: {render_item['title']}"] * 2,
    }
    # This guest receives inputs, never expected values or pass/fail checks.
    program = (
        "import json,sys,subprocess\nfrom pathlib import Path\nsys.path.insert(0,'/candidate')\n"
    )
    program += "data=" + repr(inputs) + "\nnonce=" + repr(nonce) + "\n"
    program += r"""
from taskapp import store,client_a,client_b
observed={}
for name,operation,items,include_done in data['calls']:
 try:
  rows=store.ordered(items) if operation=='ordered' else store.select(items,include_done)
  observed[name]=[row['id'] for row in rows]
 except Exception as error:observed[name]={'error':type(error).__name__}
try:observed['renderers']=[client_a.render(data['render']),client_b.render(data['render'])]
except Exception as error:observed['renderers']={'error':type(error).__name__}
bootstrap="import sys,runpy;sys.path.insert(0,'/candidate');runpy.run_module('taskapp.cli',run_name='__main__')"
for name,content in [('cli_json',json.dumps(data['cli_items'])),('cli_error','{not-json')]:
 path=Path('/tmp/'+name+'.json');path.write_text(content)
 try:
  with open('/tmp/'+name+'.stdout','w+b') as out,open('/tmp/'+name+'.stderr','w+b') as err:
   run=subprocess.run([sys.executable,'-I','-B','-c',bootstrap,'--store',str(path)],stdin=subprocess.DEVNULL,stdout=out,stderr=err,timeout=5)
   truncated=out.tell()>65536 or err.tell()>65536;out.seek(0);err.seek(0)
   observed[name]={'exit_code':run.returncode,'stdout':out.read(65536).decode(errors='replace'),'stderr':err.read(65536).decode(errors='replace'),'truncated':truncated}
 except Exception as error:observed[name]={'error':type(error).__name__}
print(json.dumps({'nonce':nonce,'observed':observed},sort_keys=True))
"""
    result = execute(program)
    observations = {}
    complete = False
    try:
        frame = json.loads(result["stdout"])
        complete = (
            isinstance(frame, dict)
            and frame.get("nonce") == nonce
            and isinstance(frame.get("observed"), dict)
        )
        if complete:
            observations = frame["observed"]
    except (ValueError, TypeError):
        pass
    checks = {name: observations.get(name) == value for name, value in expected.items()}
    good_cli, bad_cli = observations.get("cli_json", {}), observations.get("cli_error", {})
    checks["cli_json"] = False
    try:
        payload = json.loads(good_cli["stdout"])
        checks["cli_json"] = (
            good_cli["exit_code"] == 0
            and not good_cli["stderr"]
            and not good_cli["truncated"]
            and payload["count"] == 2
            and [row["id"] for row in payload["items"]] == expected["numeric"]
        )
    except (ValueError, TypeError, KeyError):
        pass
    checks["cli_error"] = (
        isinstance(bad_cli, dict)
        and bad_cli.get("exit_code") == 2
        and "Invalid task file" in bad_cli.get("stderr", "")
        and "Traceback" not in bad_cli.get("stderr", "")
        and not bad_cli.get("stdout")
        and not bad_cli.get("truncated", True)
    )
    passed = (
        result["exit_code"] == 0
        and result["exit_verified"]
        and not result["timed_out"]
        and complete
        and all(checks.values())
    )
    return {
        **result,
        "completion_frame_valid": complete,
        "observed_behaviour": observations,
        "protected_checks": checks,
        "passed": passed,
        "expectations_location": "trusted_controller_outside_candidate_process",
        "cli_module_executed": bool(
            complete
            and all(
                isinstance(observations.get(key), dict)
                and type(observations[key].get("exit_code")) is int
                for key in ("cli_json", "cli_error")
            )
        ),
    }


def run_regression_tests(execute: Callable[[str], dict[str, Any]], prefix: str) -> dict[str, Any]:
    nonce = secrets.token_hex(12)
    program = prefix + "\nimport json,sys,unittest\nsys.path.insert(0,'/candidate')\n"
    program += "suite=unittest.defaultTestLoader.discover('/candidate/tests',pattern='test_regressions.py')\n"
    program += "result=unittest.TextTestRunner(stream=sys.stderr,verbosity=1).run(suite)\n"
    program += (
        "print('POTBOT_TEST_RESULT:'+json.dumps({'nonce':"
        + repr(nonce)
        + ",'ran':result.testsRun,'successful':result.wasSuccessful(),'failures':len(result.failures),'errors':len(result.errors)}))\n"
    )
    program += "raise SystemExit(0 if result.wasSuccessful() and result.testsRun>0 else 1)\n"
    native = execute(program)
    summary = None
    for line in native["stdout"].splitlines():
        if line.startswith("POTBOT_TEST_RESULT:"):
            try:
                candidate = json.loads(line.partition(":")[2])
                if (
                    candidate.get("nonce") == nonce
                    and type(candidate.get("ran")) is int
                    and type(candidate.get("successful")) is bool
                ):
                    summary = candidate
            except (ValueError, TypeError, AttributeError):
                pass
    executed = bool(
        summary and summary["ran"] > 0 and not native["timed_out"] and native["exit_verified"]
    )
    successful = bool(summary and summary["successful"])
    return {
        **native,
        "test_summary": summary,
        "tests_executed": executed,
        "successful_tests": bool(executed and native["exit_code"] == 0 and successful),
        "failed_tests": bool(executed and native["exit_code"] == 1 and not successful),
    }


def reproduce_app_behaviour(execute: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
    nonce = secrets.token_hex(12)
    inputs = {
        "numeric": [{"id": "ten", "priority": "10"}, {"id": "two", "priority": "2"}],
        "missing": [{"id": "none"}, {"id": "normal", "priority": 3}],
        "completed": [{"id": "done", "done": True}, {"id": "open"}],
    }
    expected = {"numeric": ["two", "ten"], "missing": ["normal", "none"], "completed": ["open"]}
    program = "import json,sys\nsys.path.insert(0,'/candidate')\n"
    program += "data=" + repr(inputs) + "\nnonce=" + repr(nonce) + "\n"
    program += r"""
from taskapp.store import ordered,select
observed={}
for name,items in data.items():
 try:observed[name]=[row['id'] for row in (select(items) if name=='completed' else ordered(items))]
 except Exception as error:observed[name]={'error':type(error).__name__}
print(json.dumps({'nonce':nonce,'observed':observed},sort_keys=True))
"""
    native = execute(program)
    complete = False
    observed = {}
    try:
        frame = json.loads(native["stdout"])
        complete = (
            isinstance(frame, dict)
            and frame.get("nonce") == nonce
            and isinstance(frame.get("observed"), dict)
            and set(frame["observed"]) == set(inputs)
        )
        if complete:
            observed = frame["observed"]
    except (ValueError, TypeError):
        pass
    valid = bool(
        complete
        and native["exit_code"] == 0
        and native["exit_verified"]
        and not native["timed_out"]
    )
    facts = {
        name: {
            "input": inputs[name],
            "expected": answer,
            "observed": observed.get(name),
            "reproduced": valid and observed.get(name) != answer,
        }
        for name, answer in expected.items()
    }
    return {
        "native": native,
        "completion_frame_valid": valid,
        "facts": facts,
        "reproduced": any(row["reproduced"] for row in facts.values()),
    }
