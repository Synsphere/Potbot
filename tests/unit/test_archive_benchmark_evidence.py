import csv
import gzip
import json
from pathlib import Path

import pytest

from scripts.archive_benchmark_evidence import archive, digest, project, verify


def test_projection_preserves_metrics_but_withholds_sensitive_text():
    record = {
        "model": "qwen3.5:4b-q4_K_M",
        "passed": True,
        "elapsed_s": 0.25,
        "request_sha256": "a" * 64,
        "options": {"num_ctx": 2048, "think": False},
        "profile": "native-chat-v1",
        "raw": "private output",
        "user": "private prompt",
        "system": "private instruction",
        "api_key": "test-secret",
        "base_url": "https://private.example/api",
        "response": {"content": "private response", "output_tokens": 14},
        "artifact": "b" * 64,
        "path": "C:/Users/Example/private.txt",
    }
    clean = project(record)
    assert clean["model"] == record["model"]
    assert clean["passed"] is True
    assert clean["elapsed_s"] == 0.25
    assert clean["options"] == {"num_ctx": 2048, "think": False}
    assert clean["request_sha256"] == "a" * 64
    assert clean["artifact"] == "b" * 64
    assert clean["response"]["output_tokens"] == 14
    assert clean["raw"]["_withheld_sha256"]
    serialized = json.dumps(clean)
    for secret in (
        "private output",
        "private prompt",
        "private instruction",
        "test-secret",
        "private.example",
        "private response",
        "Example/private.txt",
    ):
        assert secret not in serialized


def test_archive_captures_rows_errors_and_provenance(tmp_path: Path):
    src = tmp_path / "source"
    run = src / "run1-example"
    run.mkdir(parents=True)
    journal = run / "journal.jsonl"
    original = (
        b'{"case":"one","phase":"dispatch"}\n'
        b'{"case":"one","phase":"terminal","passed":false,"raw":"answer"}\n'
        b'{"case":"unfinished"'
    )
    journal.write_bytes(original)
    (run / "report.json").write_text('[{"scored":1,"passed":0,"qualified":false}]')
    (run / "tokenizer.json").write_text('{"ignored":true}')
    ignored = src / "unrelated"
    ignored.mkdir()
    (ignored / "report.json").write_text('{"ignored":true}')
    dst = tmp_path / "archive"
    result = archive(src, dst, "2026-12-25T06:00:00Z")
    assert verify(dst) == result
    assert result["source_files"] == 2
    assert result["source_records"] == 4
    assert result["unparsed_records"] == 1
    assert result["qualification_authority"] == "none"
    assert journal.read_bytes() == original
    with gzip.open(dst / "results.jsonl.gz", "rt", encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream]
    row = next(x for x in rows if x["source"].endswith("journal.jsonl"))
    assert row["source_sha256"] == digest(original)
    assert row["records"][1]["passed"] is False
    assert "_unparsed_sha256" in row["records"][2]
    with (dst / "run-index.csv").open(newline="", encoding="utf-8") as stream:
        assert list(csv.DictReader(stream))[0]["source_files"] == "2"
    snapshot = (dst / "results.jsonl.gz").read_bytes()
    second = tmp_path / "second"
    archive(src, second, "2026-12-25T06:00:00Z")
    assert (second / "results.jsonl.gz").read_bytes() == snapshot
    with (dst / "results.jsonl.gz").open("ab") as output:
        output.write(b"tampered")
    with pytest.raises(ValueError, match="digest mismatch"):
        verify(dst)


def test_archive_rejects_output_inside_run(tmp_path: Path):
    src = tmp_path / "run1"
    src.mkdir()
    (src / "report.json").write_text("{}")
    with pytest.raises(ValueError, match="overlaps"):
        archive(tmp_path, src / "output", "2026-12-25T06:00:00Z")
