"""Offline equivalence test of pinned typed Home runtime against retained evidence.

Supply the two archived public-safe synthetic qualification ZIPs explicitly.
No live service, external tool, or private context is accessed.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from potbot.domain.serialization import content_hash
from potbot.models.typed_home_specialists import (
    VerifiedReceiptBinding,
    run_typed_home_stage,
    run_typed_home_synthesis,
)

STAGE_ARCHIVE_SHA256 = "730fb6c732cac94de35b296245e5275901d7b4014aab5ed196281dfab49dce89"
SYNTHESIS_ARCHIVE_SHA256 = "8d304f40edb1fc6167bc06fba387626165ee7b5a0b8aa48a6a4b7a876a913d6c"


def verify_archive(path: Path, sha: str) -> None:
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
            raise ValueError("Archive identity differs from retained qualification")
    with ZipFile(path) as z:
        if z.testzip() is not None:
            raise ValueError("Archive CRC failure")
        for line in z.read("SHA256SUMS").decode().splitlines():
            digest, name = line.split(maxsplit=1)
            if hashlib.sha256(z.read(name.strip())).hexdigest() != digest:
                raise ValueError("Retained evidence member identity differs")


def bindings(case):
    out = []
    for branch in case["context"]["branches"]:
        for record in branch["investigation"]:
            if record["status"] != "completed":
                continue
            for finding in record["findings"]:
                if finding["receipt_ref"] is None:
                    continue
                # Only the authored synthetic ledger fixtures are used here.
                if finding["source_sha256"] != content_hash(finding["excerpt"]):
                    raise ValueError("Synthetic source identity differs")
                out.append(
                    VerifiedReceiptBinding(
                        record["channel"],
                        finding["receipt_ref"],
                        finding["source_ref"],
                        finding["source_sha256"],
                        hashlib.sha256(finding["excerpt"].encode()).hexdigest(),
                    )
                )
    return tuple(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stages", type=Path, required=True)
    parser.add_argument("--synthesis", type=Path, required=True)
    args = parser.parse_args()
    verify_archive(args.stages, STAGE_ARCHIVE_SHA256)
    verify_archive(args.synthesis, SYNTHESIS_ARCHIVE_SHA256)
    counts = collections.Counter()
    with ZipFile(args.stages) as z:
        for role in ("hypothesis_generator", "critic"):
            by = {r["id"]: r["case"] for r in json.loads(z.read(role + "-holdout.json"))}
            for name in sorted(z.namelist()):
                if not name.startswith(role + "-holdout-batch-") or not name.endswith(".jsonl"):
                    continue
                for line in z.read(name).splitlines():
                    x = json.loads(line)
                    if x["event"] != "terminal":
                        continue
                    c = by.pop(x["id"])
                    literal = run_typed_home_stage(role, c["facts"], c["contexts"][role])
                    if literal != x["raw"]["literal_output"]:
                        raise ValueError("Stage runtime differs from retained prediction")
                    counts[role] += 1
            if by:
                raise ValueError("Missing retained stage result")
    with ZipFile(args.synthesis) as z:
        for level in ("simple", "standard", "complex"):
            for split in ("holdout", "extension"):
                key = f"{level}-{split}"
                by = {r["id"]: r["case"] for r in json.loads(z.read(key + ".json"))}
                for name in sorted(z.namelist()):
                    if not name.startswith(key + "-batch-") or not name.endswith(".jsonl"):
                        continue
                    for line in z.read(name).splitlines():
                        x = json.loads(line)
                        if x["event"] != "terminal":
                            continue
                        c = by.pop(x["id"])
                        literal = run_typed_home_synthesis(c["task"], c["context"], bindings(c))
                        if literal != x["raw"]["literal_output"]:
                            raise ValueError("Synthesis runtime differs from retained prediction")
                        counts[key] += 1
                if by:
                    raise ValueError("Missing retained synthesis result")
    if sum(counts.values()) != 2578:
        raise ValueError("Equivalence did not cover the complete retained holdouts")
    print(
        json.dumps(
            {"byte_identical_literal_outputs": dict(counts), "total": sum(counts.values())},
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
