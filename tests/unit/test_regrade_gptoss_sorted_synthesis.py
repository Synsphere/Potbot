"""Actual retained evidence replay plus tamper and partial-cohort checks."""

import gzip
import json
from pathlib import Path

import pytest

from scripts.regrade_gptoss_sorted_synthesis import regrade

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = (
    ROOT
    / "benchmarks/evidence/2026-12-25-receipt-sort-and-vision/run401-gptoss20b-sorted-receipt-fresh-complex-synthesis"
)


def test_native_retained_receipt_order_adapter_is_independently_qualified():
    manifest = gzip.decompress((EVIDENCE / "manifest.json.gz").read_bytes())
    journal = gzip.decompress((EVIDENCE / "journal.jsonl.gz").read_bytes())
    report = regrade(manifest, journal)
    assert report["qualification"]["offline_qualified"]
    assert report["qualification"]["raw_passed"] == 52
    assert report["qualification"]["passed"] == 53
    lines = journal.splitlines()
    partial = regrade(manifest, b"\n".join(lines[:-2]) + b"\n")
    assert not partial["qualification"]["offline_qualified"]
    rows = [json.loads(line) for line in lines]
    rows[1]["normalized"] = "{}"
    with pytest.raises(ValueError, match="Independent raw/adapted score"):
        regrade(manifest, ("\n".join(json.dumps(x) for x in rows) + "\n").encode())


def test_full_medium_retained_receipts_uses_110_case_gate():
    evidence = (
        ROOT
        / "benchmarks/evidence/2026-12-25-medium-synthesis-and-neural-ocr/run403-gptoss20b-sorted-receipt-fresh-standard-synthesis"
    )
    manifest = gzip.decompress((evidence / "manifest.json.gz").read_bytes())
    journal = gzip.decompress((evidence / "journal.jsonl.gz").read_bytes())
    result = regrade(manifest, journal)
    assert result["qualification"]["offline_qualified"]
    assert result["qualification"]["passed"] == 110
    assert result["qualification"]["raw_passed"] == 106
    assert not regrade(manifest, b"\n".join(journal.splitlines()[:-2]) + b"\n")["qualification"][
        "offline_qualified"
    ]
