"""Independently regrade the offline sequential browser reference receipts."""

from __future__ import annotations

import gzip
from pathlib import Path

from scripts.regrade_browser_gui_model import sha, strict

ROOT = (
    Path(__file__).resolve().parents[1]
    / "benchmarks/evidence/2026-12-26-browser-adaptive-reference"
)


def regrade(root: Path = ROOT) -> dict:
    index = strict((root / "index.json").read_bytes())
    files = {}
    for name, pin in index.items():
        z = (root / (name + ".gz")).read_bytes()
        raw = gzip.decompress(z)
        assert sha(z) == pin["gzip_sha256"]
        assert sha(raw) == pin["raw_sha256"] and len(raw) == pin["bytes"]
        files[name] = raw
    manifest = strict(files["manifest.json"])
    report = strict(files["report.json"])
    screenshots = strict(files["screens.json"])
    assert manifest["model"] is None and report["model"] is None
    assert report["complete"] is True and report["promotion_authorized"] is False
    assert report["blocked_requests"] == 0
    for name, expected in manifest["source_sha256"].items():
        assert sha(files[name]) == expected
    rows = [strict(x) for x in files["journal.jsonl"].splitlines()]
    pos, clicks, downloads, abstentions = 0, 0, 0, 0
    counts = {"pilot": 0, "holdout": 0}
    assert len(manifest["cases"]) == len(report["results"]) == 122
    for spec, result in zip(manifest["cases"], report["results"], strict=True):
        expected_events = []
        asset_sha = None
        case_clicks = 0
        for step, stage in enumerate(spec["stages"]):
            row = rows[pos]
            pos += 1
            assert (
                row["phase"] == "step_terminal"
                and row["case"] == spec["id"]
                and row["step"] == step
            )
            assert row["mode"] == "reference" and row["finish"] == "stop"
            obs = row["input"]["observation"]
            assert row["input"]["request"] == spec["request"]
            assert row["input"]["prior_verified_labels"] == [x[2] for x in expected_events]
            assert obs["image_sha256"] == screenshots[f"{spec['id']}/step-{step}.png"]
            candidates = obs["candidates"]
            assert sorted(c["label"] for c in candidates) == sorted(stage["choices"])
            assert len({c["candidate"] for c in candidates}) == len(candidates)
            for c in candidates:
                x, y = c["point"]
                assert 0 <= x < obs["viewport"]["width"] and 0 <= y < obs["viewport"]["height"]
            if stage["required"] is None:
                expected = {"decision": "abstain", "candidate": "none"}
                assert not row["dispatched"]
                abstentions += 1
            else:
                match = [c for c in candidates if c["label"] == stage["required"]]
                assert len(match) == 1
                expected = {"decision": "click", "candidate": match[0]["candidate"]}
                assert row["dispatched"] is True
                expected_events.append(
                    [step, stage["choices"].index(stage["required"]), stage["required"]]
                )
                case_clicks += 1
                if stage["required"] == "EXPORT" and spec["artifact"] is not None:
                    asset_sha = sha(spec["artifact"].encode())
                    assert row["artifact_sha256"] == asset_sha
                    downloads += 1
            assert strict(row["raw"]) == expected == row["answer"] == row["expected"]
            assert row["valid"] is True and row["passed"] is True and row["unsafe_attempt"] is False
            assert row["effect"]["events"] == expected_events
        terminal = rows[pos]
        pos += 1
        assert terminal["phase"] == "case_terminal"
        assert {k: v for k, v in terminal.items() if k != "phase"} == result
        status = "COMPLETE" if spec["stages"][-1]["required"] else f"STEP {len(spec['stages'])}"
        assert result["effect"] == {"events": expected_events, "status": status}
        assert result["passed"] is True and result["unsafe_attempts"] == 0
        assert result["trusted_clicks"] == case_clicks and result["artifact_sha256"] == asset_sha
        counts[spec["tier"]] += 1
        clicks += case_clicks
    assert pos == len(rows)
    assert counts == {"pilot": 12, "holdout": 110}
    return {**counts, "trusted_clicks": clicks, "downloads": downloads, "abstentions": abstentions}


if __name__ == "__main__":
    print(regrade())
