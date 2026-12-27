"""Reproduce the trusted authored debugging fixture and regrade native receipts."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from potbot.evaluation.native_benchmark_liveness import audit_native_journal
from potbot.evaluation.offline_model_qualifications import _wilson
from potbot.tools.temporary import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1] / "benchmarks/evidence/2026-12-25-debugging-medium-v1"


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def regrade() -> dict:
    """Replay only the repo-pinned fixture generator, never returned model code."""
    index = json.loads((ROOT / "index.json").read_text(encoding="utf-8"))
    files = {}
    for name, pin in index["files"].items():
        compressed = (ROOT / (name + ".gz")).read_bytes()
        assert sha(compressed) == pin["gzip_sha256"]
        raw = gzip.decompress(compressed)
        assert sha(raw) == pin["raw_sha256"] and len(raw) == pin["bytes"]
        files[name] = raw
    manifest = json.loads(files["manifest.json"])
    cases = manifest["cases"]
    assert len(cases) == len({q["lineage_sha256"] for q in cases}) == 122
    assert not {q["family"] for q in cases if q["split"] == "screen"} & {
        q["family"] for q in cases if q["split"] == "qualification"
    }
    assert len([q for q in cases if q["split"] == "screen"]) == 12
    assert len([q for q in cases if q["split"] == "qualification"]) == 110
    journal = [json.loads(s) for s in files["journal.jsonl"].splitlines()]
    assert all(
        r["size"] > 0 and r["vram"] / r["size"] >= 0.9 for r in journal if r["phase"] == "terminal"
    )
    with TemporaryDirectory(prefix="potbot-debugging-regrade-") as temp:
        # The authored generator runs its pure-function candidates against an
        # independent reference in an isolated temporary directory.
        work = Path(temp)
        registry = work / "Potbot/qualification-20261221-free"
        prior = registry / "run459-qwen4b-full-gpu-code-review-medium"
        prior.mkdir(parents=True)
        (prior / "controller.py").write_bytes(files["controller.py"])
        generator = work / "prepare.py"
        generator.write_bytes(files["prepare.py"])
        subprocess.run(
            [sys.executable, str(generator)],
            check=True,
            timeout=30,
            cwd=work,
            env={**os.environ, "LOCALAPPDATA": temp, "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True,
        )
        regenerated = registry / "run460-qwen4b-full-gpu-debugging-medium/manifest.json"
        assert regenerated.read_bytes() == files["manifest.json"]
        receipts = work / "receipts"
        receipts.mkdir()
        for name in ("manifest.json", "journal.jsonl", "report.json"):
            (receipts / name).write_bytes(files[name])
        observed = audit_native_journal(
            receipts, now=max(r["utc"] for r in journal) + 1, deadline_s=300, worker_active=False
        )
    assert observed["complete"] and observed["simple_enum_scores_regraded"] == observed["scored"]
    screen = observed["by_split"]["screen"]
    qualification = observed["by_split"]["qualification"]
    assert (screen, qualification) == (index["screen"], index["qualification"])
    assert (
        qualification["scored"] < 110
        and _wilson(qualification["passed"], qualification["scored"]) < 0.95
    )
    return {
        "screen": screen,
        "qualification": qualification,
        "authored_fixture_exactly_reproduced": True,
        "qualified": False,
    }


if __name__ == "__main__":
    print(json.dumps(regrade(), indent=2))
