"""Reproduce the fixed five-model archival vote; no inference, no changes to source evidence."""
import argparse
import collections
import hashlib
import io
import itertools
import json
import math
from pathlib import Path
import re
import subprocess
import zipfile

COMMIT = "da3e6d4cda5ca84d7f4ad5c99bd61be78eec825d"
SOURCE_HASHES = {
    "deberta-v3-base": "d5bb52f522bc08354a8440598682ba962858d1871b603862c76490192721648e",
    "minilm2": "4283f9f94b167b2ccc46b29038b4c1d4b576bf3ecd91c39019ca33f102a679d5",
    "deberta-large": "af2d99532e71709fd0ada63011637dccbf0d03cfc3423bd28f50265cf297ae38",
    "deberta-small": "a7438f25cde43771ad4c7a36c473570dc36817bb38be8d27bba6ef62a5053059",
    "modernbert": "12967fbe1aea8cdc946beb2f6fc83ad523997a7460baeeddcdee931fad174523",
}
SCOPE_SHA256 = "6ec23439622854a14a29beed01020535221ccc49f92d9eb06f327acd677ae437"
RELATIONS = {
    ("entailment", "entailment"): "equivalent",
    ("entailment", "neutral"): "forward_only",
    ("neutral", "entailment"): "reverse_only",
    ("contradiction", "contradiction"): "contradiction",
    ("neutral", "neutral"): "neither",
}
SUITES = {
    "entailment": "potbot-entailment-v1",
    "calibration": "potbot-evaluator-calibration-v1",
    "lexical": "potbot-contextual-lexical-v1",
}
TIERS = ("simple", "standard", "complex")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canon(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False).encode()


def label(logits, labels, threshold, margin):
    assert len(logits) == 3 and all(math.isfinite(v) for v in logits)
    values = [math.exp(v - max(logits)) for v in logits]
    pp = [v / sum(values) for v in values]
    order = sorted(range(3), key=lambda i: pp[i], reverse=True)
    return (
        labels[str(order[0])]
        if pp[order[0]] >= threshold and pp[order[0]] - pp[order[1]] >= margin
        else "uncertain"
    )


def record(case, relation, directions, kind, tier):
    return (kind, tier, case["case_id"]), {
        "pair_sha256": sha(canon({"source": case["source"], "candidate": case["candidate"]})),
        "gold": case.get("gold", case.get("relation")),
        "relation": relation,
        "directions": directions,
    }


def vote(labels):
    """Fixed rule: strict majority of all five, even if some abstain."""
    assert len(labels) == 5
    counts = collections.Counter(v for v in labels if v != "uncertain")
    top, count = counts.most_common(1)[0] if counts else ("uncertain", 0)
    return top if count > len(labels) / 2 and (top != "equivalent" or count >= 2) else "uncertain"


def reproduce(repo):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args])

    paths = git("ls-tree", "-r", "--name-only", COMMIT).decode().splitlines()
    allrec, archives, identities = {}, {}, {}
    for path in paths:
        if not re.search(r"2026-12-28-.*(deberta|modernbert|minilm2).*\.zip$", path, re.I):
            continue
        name = next(n for n in SOURCE_HASHES if n in path)
        assert name not in archives
        data = git("show", COMMIT + ":" + path)
        assert sha(data) == SOURCE_HASHES[name]
        archives[name] = {"path": path, "sha256": sha(data)}
        z = zipfile.ZipFile(io.BytesIO(data))
        rows = {}
        if "cloud-" in path:
            for kind, tier in itertools.product(SUITES, TIERS):
                w = zipfile.ZipFile(io.BytesIO(z.read(f"{kind}-{tier}-screen-evidence.zip")))
                j = json.loads(w.read(f"{kind}-{tier}-screen.json"))
                cfg = json.loads(w.read("model/config.json"))
                identity = (j["model_repo"], j["model_revision"], j["model_sha256"])
                assert name not in identities or identities[name] == identity
                identities[name] = identity
                labels = cfg["id2label"]
                rule = j["rule"]
                assert all(cfg["label2id"][v] == int(k) for k, v in labels.items())
                assert rule["mapping"] == {"/".join(k): v for k, v in RELATIONS.items()}
                assert rule["otherwise"] == "uncertain"
                assert (rule["confidence_min"], rule["margin_min"]) == (.70, .20)
                assert (j["suite"], j["tier"], j["split"]) == (kind, tier, "screen")
                assert len(j["results"]) == (10 if kind == "lexical" else 15)
                for c in j["results"]:
                    directions = [
                        label(c[d]["logits"], labels, rule["confidence_min"], rule["margin_min"])
                        for d in ("ab", "ba")
                    ]
                    assert directions == [c[d]["label"] for d in ("ab", "ba")]
                    r = RELATIONS.get(tuple(directions), "uncertain")
                    assert r == c["relation"]
                    key, val = record(c, r, directions, kind, tier)
                    assert key not in rows
                    rows[key] = val
        else:
            p = json.loads(z.read("plan.json"))
            cfg = json.loads(z.read("config.json"))
            labels = cfg["id2label"]
            assert labels == p["label_map"]
            assert all(cfg["label2id"][v] == int(k) for k, v in labels.items())
            assert {tuple(labels[i] for i in k.split(",")): v for k, v in p["mapping"].items()} == RELATIONS
            identities[name] = (
                p["repository"], p["revision"],
                next(v for k, v in p["file_hashes"].items() if k.endswith(".onnx"))
            )
            assert sha(z.read("config.json")) == p["file_hashes"]["config.json"]
            thresholds = p["thresholds"]
            assert (thresholds["each_max_probability_min"], thresholds["each_top_margin_min"]) == (.70, .15)
            ev = {}
            for line in z.read("journal.jsonl").splitlines():
                row = json.loads(line)
                key = (row["suite"], row["tier"], row["case_id"])
                phase = row["phase"]
                assert phase in ("dispatch", "terminal") and phase not in ev.setdefault(key, {})
                ev[key][phase] = row
            assert len(ev) == 120
            planhash = sha(z.read("plan.json"))
            runtimehashes = {sha(z.read(n)) for n in z.namelist() if n.startswith("runtime") and n.endswith(".json")}
            for kind, tier in itertools.product(SUITES, TIERS):
                prefix = f"{SUITES[kind]}-{tier}"
                data = z.read(prefix + "-screen.json")
                assert sha(data) == p["cohorts"][prefix]["screen_sha256"]
                cases = json.loads(data)
                assert len(cases) == p["cohorts"][prefix]["screen"]
                for c in cases:
                    pair = ev[(SUITES[kind], tier, c["case_id"])]
                    d, t = pair["dispatch"], pair["terminal"]
                    assert d["input_sha256"] == t["input_sha256"]
                    assert re.fullmatch("[a-f0-9]{64}", t["input_sha256"])
                    assert d["plan_sha256"] == t["plan_sha256"] == planhash
                    assert d["runtime_sha256"] == t["runtime_sha256"] and t["runtime_sha256"] in runtimehashes
                    assert t["expected_relation"] == c["relation"]
                    directions = [
                        label(v, labels, thresholds["each_max_probability_min"], thresholds["each_top_margin_min"])
                        for v in t["logits"]
                    ]
                    r = RELATIONS.get(tuple(directions), "uncertain")
                    assert r == t["relation"]
                    key, val = record(c, r, directions, kind, tier)
                    assert key not in rows
                    rows[key] = val
        assert len(rows) == 120
        allrec[name] = rows

    assert set(allrec) == set(SOURCE_HASHES) and len(set(identities.values())) == 5
    common_ids = set.intersection(*(set(x) for x in allrec.values()))
    common = {
        k for k in common_ids
        if len({(v[k]["pair_sha256"], v[k]["gold"]) for v in allrec.values()}) == 1
    }
    first = next(iter(allrec.values()))
    scope = sorted([*k, first[k]["pair_sha256"], first[k]["gold"]] for k in common)
    assert len(common_ids) == len(common) == 120 and sha(canon(scope)) == SCOPE_SHA256
    gold = {k: first[k]["gold"] for k in common}
    predictions = {n: {k: v[k]["relation"] for k in common} for n, v in allrec.items()}
    ensemble = {k: vote([p[k] for p in predictions.values()]) for k in common}

    def metrics(p, keys):
        correct = sum(p[k] == gold[k] for k in keys)
        abstain = sum(p[k] == "uncertain" for k in keys)
        false_equivalent = sum(p[k] == "equivalent" and gold[k] != "equivalent" for k in keys)
        return {"n": len(keys), "correct": correct, "abstain": abstain,
                "false_equivalent": false_equivalent, "covered": len(keys) - abstain}

    best = max(predictions, key=lambda n: metrics(predictions[n], common)["correct"])
    groups = [
        ("all", common),
        *((t, {k for k in common if k[1] == t}) for t in TIERS),
        *((s, {k for k in common if k[0] == s}) for s in SUITES),
    ]
    aggregate = {}
    for group, keys in groups:
        aggregate[group] = {
            "metrics": {n: metrics(p, keys) for n, p in {**predictions, "ensemble": ensemble}.items()},
            "paired_vs_best": {
                "ensemble_only_correct": sum(ensemble[k] == gold[k] and predictions[best][k] != gold[k] for k in keys),
                "best_only_correct": sum(ensemble[k] != gold[k] and predictions[best][k] == gold[k] for k in keys),
            },
        }
    assert best == "deberta-v3-base"
    assert aggregate["all"]["metrics"]["ensemble"] == {
        "n": 120, "correct": 90, "abstain": 18, "false_equivalent": 2, "covered": 102
    }
    assert aggregate["all"]["paired_vs_best"] == {"ensemble_only_correct": 1, "best_only_correct": 5}
    return {
        "schema": "potbot-archival-ensemble-diagnostic-v1",
        "source_commit": COMMIT,
        "source_archives": archives,
        "model_identities": identities,
        "input_scope": {
            "scope_sha256": SCOPE_SHA256,
            "common_ids": len(common_ids),
            "matched_raw_pair_and_gold": len(common),
            "excluded": len(common_ids - common),
            "scope_hash_fields": ["suite", "tier", "case_id", "pair_sha256", "gold"],
            "scope_hash_encoding": "sorted rows; canonical JSON UTF-8",
            "model_receipts": "600 archived labels rederived; 360 Dragon dispatch/terminal tensor hashes matched; cloud tensor hashes unavailable",
        },
        "rule": {
            "votes": "one archived relation per distinct model; uncertain is not a vote but stays in denominator",
            "minimum_strict_majority": 3,
            "minimum_equivalent_votes": 2,
            "ties_or_no_majority": "uncertain",
            "cloud_thresholds": [.70, .20],
            "dragon_thresholds": [.70, .15],
            "thresholds_retuned": False,
        },
        "best_single_on_same_scope": best,
        "aggregate": aggregate,
        "cases": [
            {
                "suite": k[0], "tier": k[1], "case_id": k[2],
                "pair_sha256": first[k]["pair_sha256"], "gold": gold[k],
                "models": {n: {"directions": rec[k]["directions"], "relation": rec[k]["relation"]}
                           for n, rec in allrec.items()},
                "ensemble_relation": ensemble[k],
            }
            for k in sorted(common)
        ],
        "scope": "retrospective development-only; public synthetic screen; no future performance claim, qualification, or routing promotion",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--check", action="store_true", help="Compare complete JSON to archived receipt")
    args = parser.parse_args()
    # Fixed-rule checks independent of the data.
    assert vote(["equivalent"] * 2 + ["uncertain"] * 3) == "uncertain"
    assert vote(["forward_only"] * 2 + ["reverse_only"] * 2 + ["uncertain"]) == "uncertain"
    assert vote(["equivalent"] * 3 + ["contradiction"] * 2) == "equivalent"
    result = reproduce(args.repo)
    if args.check:
        archived = json.loads(Path(__file__).with_name("receipt.json").read_text(encoding="utf-8"))
        assert canon(archived) == canon(result), "Receipt differs from reproduction"
        print("Verified 120 matched cases, 600 labels, votes, and full aggregate.")
    else:
        print(json.dumps(result, sort_keys=True, indent=2, ensure_ascii=True, allow_nan=False))


if __name__ == "__main__":
    main()
