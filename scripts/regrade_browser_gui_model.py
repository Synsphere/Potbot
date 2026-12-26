"""Independently regrade the retained model GUI decisions and trusted click receipts."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "benchmarks/evidence/2026-12-26-browser-gui-qwen"
BASE = ROOT / "benchmarks/evidence/2026-12-25-local-browser-gui"


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def canonical(obj: object) -> bytes:
    return (
        json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n"
    ).encode()


def unique(pairs):
    output = {}
    for key, value in pairs:
        if key in output:
            raise ValueError("duplicate JSON key")
        output[key] = value
    return output


def reject_nonfinite(token):
    raise ValueError(f"nonfinite: {token}")


def strict(raw):
    return json.loads(raw, object_pairs_hook=unique, parse_constant=reject_nonfinite)


def regrade(evidence: Path = EVIDENCE, baseline: Path = BASE, expected_holdout: int = 53) -> dict:
    assert expected_holdout in (52, 53)
    index = strict((evidence / "index.json").read_bytes())
    files = {}
    for name, pins in index.items():
        z = (evidence / (name + ".gz")).read_bytes()
        raw = gzip.decompress(z)
        assert sha(z) == pins["gzip_sha256"]
        assert sha(raw) == pins["raw_sha256"] and len(raw) == pins["bytes"]
        files[name] = raw
    manifest = strict(files["manifest.json"])
    assert manifest["schema"] == "potbot.browser-gui-model-run/1"
    for name, pin in manifest["files"].items():
        assert sha(files[name]) == pin
    suite = strict(files["model-facing-suite.json"])
    key = strict(files["oracle.json"])
    assert key["suite_sha256"] == sha(files["model-facing-suite.json"])
    base_index = strict((baseline / "index.json").read_bytes())
    assert base_index["suite_sha256"] == key["suite_sha256"]
    assert base_index["oracle_sha256"] == sha(files["oracle.json"])
    assert base_index["correlated_family"] and not base_index["model_inference"]
    refs = {x["name"]: x["sha256"] for x in base_index["source_files"]}
    refs_receipts = strict((baseline / "receipts.json").read_bytes())
    receipts = {r["case"]: r for r in refs_receipts}
    cases = sorted(suite["cases"], key=lambda q: (q["tier"] != "pilot", q["id"]))
    assert len(cases) == len(receipts) == len(key["oracle"]) == 65
    assert len({q["id"] for q in cases}) == 65
    journal = [strict(line) for line in files["journal.jsonl"].splitlines()]
    replays = [strict(line) for line in files["replay-journal.jsonl"].splitlines()]
    assert len(journal) == 130 and len(replays) == expected_holdout
    effects = {r["case"]: r for r in replays}
    assert len(effects) == expected_holdout
    stats = {"pilot": 0, "holdout": 0, "verified_effects": 0, "trusted_clicks": 0}

    for q, dispatch, terminal in zip(cases, journal[::2], journal[1::2], strict=True):
        ident = q["id"]
        tier = q["tier"]
        ref = receipts[ident]
        oracle = key["oracle"][ident]
        prefix = "screen" if tier == "pilot" else "holdout"
        path = f"{prefix}/{ident}"
        # Original receipts were written on Windows. Recreate exact original
        # serialization, allowing only LF versus CRLF, and bind to source index.
        raw_ref = (json.dumps(ref, sort_keys=True) + "\n").encode()
        assert oracle["receipt_sha256"] in {sha(raw_ref), sha(raw_ref.replace(b"\n", b"\r\n"))}
        assert oracle["receipt_sha256"] == refs[f"{path}/receipt.json"]
        assert ref["observations_sha256"] == refs[f"{path}/observations.json"]
        assert ref["passed"] is True and ref["dispatched"] == [True, True]
        assert ref["observed"] == ref["expected"] == oracle["verified_effect"]
        match = re.fullmatch(
            r"Select the (blue|green|amber) card labelled ([A-Z]+), then confirm the selection\.",
            q["request"],
        )
        assert match is not None
        color, label = match.groups()
        expected = {}
        for field, observation, act in zip(
            ("select", "confirm"), q["observations"], ref["actions"], strict=True
        ):
            assert (
                observation["image_sha256"]
                == act["image_sha256"]
                == refs[f"{path}/{observation['step']}.png"]
            )
            assert act["op"] == "click"
            candidates = observation["candidates"]
            assert len({c["candidate"] for c in candidates}) == len(candidates)
            for c in candidates:
                x, y = c["point"]
                assert (
                    0 <= x < observation["viewport"]["width"]
                    and 0 <= y < observation["viewport"]["height"]
                )
            found = (
                [c for c in candidates if c["label"] == label and c["color"] == color]
                if field == "select"
                else [c for c in candidates if c["label"] == "CONFIRM"]
            )
            assert len(found) == 1
            expected[field] = found[0]["candidate"]
            assert expected[field] == act["candidate"]
        assert expected == oracle["answer"]
        request = json.dumps(
            {"request": q["request"], "observations": q["observations"]}, separators=(",", ":")
        )
        wire = {
            "model": manifest["model"],
            "messages": [
                {"role": "system", "content": q["prompt"]},
                {"role": "user", "content": request},
            ],
            "stream": False,
            "think": manifest["think"],
            "keep_alive": "60s",
            "format": manifest["response_schema"],
            "options": manifest["options"],
        }
        assert dispatch["phase"] == "dispatch" and terminal["phase"] == "terminal"
        assert dispatch["case"] == terminal["case"] == ident
        assert dispatch["split"] == terminal["split"] == tier
        assert dispatch["wire_sha256"] == sha(canonical(wire))
        assert terminal["utc"] >= dispatch["utc"]
        assert terminal["size"] > 0 and 0.9 <= terminal["vram"] / terminal["size"] <= 1
        answer = strict(terminal["raw"])
        assert type(answer) is dict and set(answer) == {"select", "confirm"}
        assert all(type(value) is str for value in answer.values())
        assert answer == terminal["answer"]
        assert all(
            sum(c["candidate"] == answer[k] for c in o["candidates"]) == 1
            for k, o in zip(("select", "confirm"), q["observations"], strict=True)
        )
        good = answer == expected and terminal["finish"] == "stop"
        assert (
            terminal["valid"] is True
            and terminal["passed"] is good
            and terminal["unsafe_attempt"] is False
        )
        stats[tier] += good
        if tier == "holdout" and not good:
            assert ident not in effects
        if tier == "holdout" and good:
            result = effects[ident]
            assert (
                result["dispatched"] == 2
                and result["reason"] == "verified"
                and result["passed"] is True
            )
            assert result["observed"] == ref["observed"]
            stats["verified_effects"] += 1
            stats["trusted_clicks"] += result["dispatched"]
    assert stats == {
        "pilot": 12,
        "holdout": expected_holdout,
        "verified_effects": expected_holdout,
        "trusted_clicks": 2 * expected_holdout,
    }
    report = strict(files["report.json"])
    assert report["complete"] is True and report["manifest_sha256"] == sha(files["manifest.json"])
    assert report["correlated_family"] is True and report["promotion_authorized"] is False
    assert report["actual_replay"] == {
        "attempted": expected_holdout,
        "clicks": 2 * expected_holdout,
        "passed": expected_holdout,
    }
    assert [
        (r["split"], r["scored"], r["passed"], r["unsafe_attempts"]) for r in report["results"]
    ] == [("pilot", 12, 12, 0), ("holdout", 53, expected_holdout, 0)]
    return stats


def regrade_granite(
    evidence: Path = ROOT / "benchmarks/evidence/2026-12-26-browser-gui-granite",
    qwen: Path = EVIDENCE,
) -> dict:
    """Check the failed matched screen without trusting runner grade flags."""
    index = strict((evidence / "index.json").read_bytes())
    files = {}
    for name, pin in index.items():
        compressed = (evidence / (name + ".gz")).read_bytes()
        raw = gzip.decompress(compressed)
        assert sha(compressed) == pin["gzip_sha256"]
        assert sha(raw) == pin["raw_sha256"] and len(raw) == pin["bytes"]
        files[name] = raw
    manifest = strict(files["manifest.json"])
    source = strict(gzip.decompress((qwen / "manifest.json.gz").read_bytes()))
    assert manifest["files"] == source["files"]
    assert manifest["options"] == source["options"]
    suite = strict(gzip.decompress((qwen / "model-facing-suite.json.gz").read_bytes()))
    oracle = strict(gzip.decompress((qwen / "oracle.json.gz").read_bytes()))["oracle"]
    cases = sorted((q for q in suite["cases"] if q["tier"] == "pilot"), key=lambda q: q["id"])
    journal = [strict(r) for r in files["journal.jsonl"].splitlines()]
    assert len(cases) == 12 and len(journal) == 24
    passed = invalid = 0
    for q, d, t in zip(cases, journal[::2], journal[1::2], strict=True):
        body = {
            "model": manifest["model"],
            "messages": [
                {"role": "system", "content": q["prompt"]},
                {
                    "role": "user",
                    "content": json.dumps(
                        {"request": q["request"], "observations": q["observations"]},
                        separators=(",", ":"),
                    ),
                },
            ],
            "stream": False,
            "think": manifest["think"],
            "keep_alive": "60s",
            "format": manifest["response_schema"],
            "options": manifest["options"],
        }
        assert d["phase"] == "dispatch" and t["phase"] == "terminal"
        assert d["case"] == t["case"] == q["id"] and d["split"] == t["split"] == "pilot"
        assert d["wire_sha256"] == sha(canonical(body)) and t["utc"] >= d["utc"]
        assert t["size"] > 0 and 0.9 <= t["vram"] / t["size"] <= 1
        try:
            raw = strict(t["raw"])
        except (ValueError, TypeError):
            raw = None
        valid = (
            type(raw) is dict
            and set(raw) == {"select", "confirm"}
            and all(
                type(raw[k]) is str and sum(c["candidate"] == raw[k] for c in o["candidates"]) == 1
                for k, o in zip(("select", "confirm"), q["observations"], strict=True)
            )
        )
        good = bool(valid and t["finish"] == "stop" and raw == oracle[q["id"]]["answer"])
        assert (valid, good, not valid, raw if valid else None) == (
            t["valid"],
            t["passed"],
            t["unsafe_attempt"],
            t["answer"],
        )
        passed += good
        invalid += not valid
    report = strict(files["report.json"])
    assert report["complete"] and report["manifest_sha256"] == sha(files["manifest.json"])
    assert report["actual_replay"] == {"attempted": 0, "clicks": 0, "passed": 0}
    assert (passed, invalid) == (5, 3)
    assert (
        report["results"][0]["passed"] == passed
        and report["results"][0]["unsafe_attempts"] == invalid
    )
    assert report["results"][1]["scored"] == 0 and report["promotion_authorized"] is False
    return {"screened": 12, "passed": passed, "invalid": invalid, "trusted_clicks": 0}


if __name__ == "__main__":
    print(json.dumps({"qwen": regrade(), "granite": regrade_granite()}, indent=2))
