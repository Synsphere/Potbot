"""Offline read-only verification of archived synthetic cloud pilot results."""
from pathlib import Path
import collections
import hashlib
import json
import math
import zipfile

ROOT = Path(__file__).resolve().parent


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def wilson(k, n):
    z = 1.959963984540054
    p = k / n
    return (p + z*z/(2*n) - z*math.sqrt((p*(1-p)+z*z/(4*n))/n))/(1+z*z/n)


def load(z, member):
    return json.loads(z.read(member))


def check_partition(z, prefix, rows, journal, labels, expected):
    by_id = {c["case"]: c for c in rows}
    assert len(by_id) == len(rows)
    seen = set()
    correct = false_support = 0
    assert len(journal) % 2 == 0
    for dispatch, terminal in zip(journal[::2], journal[1::2]):
        case = dispatch["case"]
        assert dispatch["phase"] == "dispatch" and terminal["phase"] == "terminal"
        assert case == terminal["case"] and case not in seen
        seen.add(case)
        c = by_id[case]
        digest = sha(canonical({"premise": c["premise"], "claim": c["claim"]}))
        assert dispatch["wire_sha256"] == digest == terminal["wire_sha256"]
        logits = terminal["raw_logits"]
        assert len(logits) == 3 and all(math.isfinite(x) for x in logits)
        label = labels[str(max(range(3), key=logits.__getitem__))]
        pred = label == "entailment"
        passed = pred == c["gold"]
        assert terminal["predicted_label"] == label and terminal["actual"] is pred
        assert terminal["passed"] is passed and terminal["gold"] is c["gold"]
        correct += passed
        false_support += pred and not c["gold"]
    assert seen == set(by_id)
    n = len(rows)
    assert (n, correct, false_support) == (expected["n"], expected["correct"], expected["false_support"])
    if "lower95" in expected:
        assert math.isclose(wilson(correct, n), expected["lower95"], abs_tol=1e-12)
    print(f"{prefix}: {correct}/{n}, {false_support} false supports, 0 unresolved")
    return n


def main():
    idx = json.loads((ROOT / "index.json").read_text())
    total = 0
    suites = {}
    for archive in idx["archives"]:
        p = ROOT / archive["filename"]
        assert sha(p.read_bytes()) == archive["sha256"] and p.stat().st_size == archive["bytes"]
        with zipfile.ZipFile(p) as z:
            assert z.testzip() is None and len(z.namelist()) == len(set(z.namelist()))
            for spec in archive["partitions"]:
                pre = spec["prefix"] + "/"
                m = load(z, pre+"manifest.json")
                assert sha(z.read(pre+"manifest.json")) == spec["manifest_sha256"]
                assert m["model"] == spec["model"] and m["revision"] == spec["revision"]
                assert m["pinned_files"] == spec["pinned_files"]
                rows = load(z, pre+spec["cases_file"])
                assert sha(z.read(pre+spec["cases_file"])) == m[spec["suite_hash_key"]]
                full = [json.loads(x) for x in z.read(pre+"journal.jsonl").splitlines()]
                if spec.get("journal_split"):
                    full = [r for r in full if r["split"] == spec["journal_split"]]
                count = check_partition(z, spec["name"], rows, full, m["settings"]["class_labels"], spec["score"])
                total += count
                suites[spec["name"]] = {(c["premise"], c["claim"]) for c in rows}
            # Validate the exact XSmall screen anchor in its separate holdout manifest.
            if "holdout/manifest.json" in z.namelist():
                m = load(z, "holdout/manifest.json")
                assert m["screen_manifest_sha256"] == sha(z.read("screen/manifest.json"))
                assert m["screen_report_sha256"] == sha(z.read("screen/report.json"))
    assert suites["small-screen"] == suites["base-screen"] == suites["xsmall-screen"]
    assert suites["base-holdout"].isdisjoint(suites["xsmall-holdout"])
    assert suites["xsmall-screen"].isdisjoint(suites["xsmall-holdout"])
    assert total == idx["total_dispatches"] == 256
    assert idx["qualification_status"] == "none_qualified" and idx["live_admission"] is False
    print(f"Verified {total} settled inference dispatches; no live admission.")


if __name__ == "__main__":
    main()
