"""Plan/run the complete advisory semantic benchmark matrix, one model at a time."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from potbot.evaluation.advanced_semantic_probes import CALIBRATION, NARRATIVE, REPEAT
from potbot.evaluation.lexical_confusion_probes import LEXICAL
from potbot.evaluation.paraphrase_probes import SCHEMA, TIERS
from potbot.evaluation.semantic_probes import DIVERSITY, ENTAILMENT, diversity_cases


def build_plan(target, splits, bank, *, with_repeats=False):
    if (
        not isinstance(target, dict)
        or not isinstance(target.get("id"), str)
        or target.get("backend") not in ("loopback_openai", "loopback_ollama_v1", "hosted")
        or "synthesis" not in target.get("roles", [])
    ):
        raise ValueError("Expected an eligible exact ModelTarget JSON")
    if (
        not splits
        or len(set(splits)) != len(splits)
        or any(s not in ("screen", "extended") for s in splits)
    ):
        raise ValueError("Invalid splits")
    if bank is not None:
        diversity_cases(bank, "screen", "clause")  # Validate the entire bank.
    rows = []
    for split in splits:
        for suite in (SCHEMA, ENTAILMENT, LEXICAL, CALIBRATION, NARRATIVE):
            for tier in TIERS:
                rows.append({"suite": suite, "tier": tier, "split": split, "unit": None})
        if bank is not None:
            for suite in (DIVERSITY, REPEAT):
                if suite == REPEAT and (not with_repeats or target["backend"] != "loopback_openai"):
                    continue
                for unit in ("clause", "story"):
                    rows.append({"suite": suite, "tier": "standard", "split": split, "unit": unit})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--targets", type=Path, nargs="+", required=True, help="Exact ModelTarget JSON files"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--bank", type=Path)
    parser.add_argument("--profile", default="raw-v1")
    parser.add_argument("--provider-policy", type=Path)
    parser.add_argument("--extended", action="store_true", help="Screen AND extended workloads")
    parser.add_argument("--repeats", action="store_true")
    parser.add_argument("--measure-device-vram", action="store_true")
    parser.add_argument("--measure-process-memory", action="store_true")
    parser.add_argument("--max-new-cases-per-run", type=int)
    parser.add_argument(
        "--confirm-inference", action="store_true", help="Without this flag, only print plan"
    )
    args = parser.parse_args()
    if args.max_new_cases_per_run is not None and args.max_new_cases_per_run < 1:
        parser.error("Invalid per-run limit")
    if args.repeats and args.bank is None:
        parser.error("Repeat workloads require the public bank")
    if not args.profile or any(
        c not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
        for c in args.profile
    ):
        parser.error("Invalid profile label")
    bank = None
    if args.bank:
        if args.bank.stat().st_size > 1_000_000:
            parser.error("Bank exceeds bound")
        bank = json.loads(args.bank.read_text(encoding="utf-8"))
    jobs = []
    seen = set()
    for file in args.targets:
        if file.stat().st_size > 65536:
            parser.error("Target exceeds bound")
        raw = file.read_bytes()
        target = json.loads(raw)
        # Use the real target validator before launching any job.
        from potbot.evaluation.agentic_model_bench import ModelTarget

        ModelTarget.from_dict(target)
        pin = hashlib.sha256(raw).hexdigest()
        if pin in seen:
            parser.error("Duplicate target")
        seen.add(pin)
        if target["backend"] == "hosted" and args.provider_policy is None:
            parser.error("Hosted models require an explicit free-provider policy")
        for row in build_plan(
            target,
            ("screen", "extended") if args.extended else ("screen",),
            bank,
            with_repeats=args.repeats,
        ):
            out = (
                args.output
                / pin
                / args.profile
                / row["suite"]
                / row["tier"]
                / row["split"]
                / (row["unit"] or "default")
            )
            cmd = [
                sys.executable,
                "-m",
                "potbot.evaluation.paraphrase_benchmark",
                "--target",
                str(file),
                "--suite",
                row["suite"],
                "--tier",
                row["tier"],
                "--split",
                row["split"],
                "--profile",
                args.profile,
                "--output",
                str(out),
                "--confirm-inference",
            ]
            if row["unit"]:
                cmd += ["--unit", row["unit"], "--bank", str(args.bank)]
            if args.provider_policy:
                cmd += ["--provider-policy", str(args.provider_policy)]
            if args.measure_device_vram and target["backend"] != "hosted":
                cmd += ["--measure-device-vram"]
            if args.measure_process_memory and target["backend"] == "loopback_ollama_v1":
                cmd += ["--measure-process-memory"]
            if args.max_new_cases_per_run is not None:
                cmd += ["--max-new-cases", str(args.max_new_cases_per_run)]
            jobs.append(
                {
                    "target": target["id"],
                    "target_sha256": pin,
                    **row,
                    "output": str(out),
                    "command": cmd,
                }
            )
    print(
        json.dumps(
            {"jobs": jobs, "advisory_only": True, "executing": args.confirm_inference}, indent=2
        ),
        flush=True,
    )
    if not args.confirm_inference:
        return 0
    # Strictly serial, no downloads/retries, and stop on unresolved dispatch.
    for job in jobs:
        if hashlib.sha256(Path(job["command"][4]).read_bytes()).hexdigest() != job["target_sha256"]:
            raise ValueError("Target changed after planning")
        subprocess.run(job["command"], check=True)
        result = json.loads((Path(job["output"]) / "report.json").read_text(encoding="utf-8"))
        if result["held_cases"] or result["remaining"]:
            print(
                "Matrix stopped at an incomplete or held run; resume with the same arguments.",
                file=sys.stderr,
            )
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
