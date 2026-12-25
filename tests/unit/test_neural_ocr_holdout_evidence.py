"""Replay every retained raw and refined neural OCR observation independently."""

import gzip
import hashlib
import json
from pathlib import Path

from potbot.evaluation.pixelcue_qualification import grade_observations

ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT / "benchmarks/evidence/2026-12-25-neural-ocr-holdout"


def test_bundled_neural_ocr_all_fixed_horizons_regrade(tmp_path):
    def read(name):
        return gzip.decompress((ARCHIVE / name).read_bytes())

    manifest = tmp_path / "suite.json"
    manifest.write_bytes(read("suite.json.gz"))
    suite = json.loads(manifest.read_bytes())
    assert len(suite["cases"]) == 726
    for label in ("raw", "refined"):
        output = tmp_path / label
        output.mkdir()
        (output / "identity.json").write_bytes(read(label + "-identity.json.gz"))
        entries = [json.loads(line) for line in read(label + "-observations.jsonl.gz").splitlines()]
        assert len(entries) == len({x["id"] for x in entries}) == 726
        assert {x["id"] for x in entries} == {x["id"] for x in suite["cases"]}
        for entry in entries:
            raw = entry["raw"].encode()
            assert hashlib.sha256(raw).hexdigest() == entry["sha256"]
            (output / (entry["id"] + ".json")).write_bytes(raw)
        for lane in ("ocr", "ocr_spatial"):
            actual = grade_observations(manifest, output, output / "identity.json", lane)
            expected = json.loads(read(label + "-" + lane + "-report.json.gz"))
            assert actual == expected
            if label == "refined" or lane == "ocr":
                assert all(t["offline_gate_passed"] for t in actual["tiers"])
            else:
                assert [t["passed"] for t in actual["tiers"]] == [295, 110, 24]
