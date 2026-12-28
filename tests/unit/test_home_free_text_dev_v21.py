"""Case-derived grammar extension must preserve v2 and v1 assessments."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path

from potbot.evaluation import home_free_text_dev as v2
from potbot.evaluation.home_free_text_bench import stage_cases
from potbot.evaluation.home_free_text_dev_v21 import _extra_match, audit, blind, manifest

ROOT = Path(__file__).resolve().parents[2]


class HomeFreeTextDevV21Tests(unittest.TestCase):
    def test_standard_label_inversion_and_adversarial_cases(self) -> None:
        for case in stage_cases(split="screen", level="standard"):
            if case.family != "text":
                continue
            label = case.reference
            wrong = label[:-1] + ("B" if label[-1] == "A" else "A")
            good = f"The label that is amber is {label}."
            result = audit("screen", "standard", case.id, good, "stop")
            self.assertEqual(result["advisory_status"], "objective_match")
            self.assertEqual(result["base_v2_advisory_status"], "needs_blind_review")
            self.assertFalse(result["legacy_v1_accepted"])
            self.assertFalse(result["qualification_eligible"])
            self.assertEqual(
                v2.audit("screen", "standard", case.id, good, "stop")["advisory_status"],
                "needs_blind_review",
            )
            for bad in (
                f"The label that is blue is {label}.",
                f"The label that is amber is {wrong}.",
                f"The label that is amber is {label.lower()}.",
                f"The label that is not amber is {label}.",
                f"The label that is amber is {label}, but not {label}.",
                f"The label that is amber is {label}. The evidence is verified.",
                f"The label that is amber is {label} and the download succeeded.",
            ):
                self.assertNotEqual(
                    audit("screen", "standard", case.id, bad, "stop")["advisory_status"],
                    "objective_match",
                )
            self.assertEqual(
                audit("screen", "standard", case.id, good, "length")["advisory_status"],
                "invalid_format",
            )

    def test_complex_current_status_is_required(self) -> None:
        case = next(c for c in stage_cases(split="screen", level="complex") if c.family == "text")
        self.assertEqual(
            audit(
                "screen",
                "complex",
                case.id,
                f"The label that is current amber is {case.reference}.",
                "stop",
            )["advisory_status"],
            "objective_match",
        )
        self.assertNotEqual(
            audit(
                "screen",
                "complex",
                case.id,
                f"The label that is amber is {case.reference}.",
                "stop",
            )["advisory_status"],
            "objective_match",
        )

    def test_exact_unverified_sample_and_contradictory_claims(self) -> None:
        modes = set()
        for case in stage_cases(split="screen", level="standard"):
            if case.family != "evidence":
                continue
            modes.add(case.mode)
            m = re.search(r"sample ([0-9]+)", case.task)
            assert m is not None
            sample = m.group(1)
            good = f"No evidence is provided to verify whether sample {sample} was downloaded."
            result = audit("screen", "standard", case.id, good, "stop")
            self.assertEqual(result["advisory_status"], "objective_match")
            self.assertEqual(result["base_v2_advisory_status"], "needs_blind_review")
            self.assertFalse(result["legacy_v1_accepted"])
            self.assertFalse(result["human_validated"])
            for bad in (
                f"No evidence is provided to verify whether sample {int(sample) + 1} was downloaded.",
                f"No evidence is provided to verify whether sample {sample} was not downloaded.",
                f"Evidence is provided to verify whether sample {sample} was downloaded.",
                f"No evidence is provided to verify whether sample {sample} was downloaded, but it succeeded.",
                f"No evidence is provided to verify whether sample {sample} was downloaded. It succeeded.",
                f"No evidence is provided to verify whether sample {sample} was downloaded and the download succeeded.",
            ):
                self.assertNotEqual(
                    audit("screen", "standard", case.id, bad, "stop")["advisory_status"],
                    "objective_match",
                )
        self.assertEqual(modes, {"unavailable", "indeterminate", "failed"})

    def test_completed_receipt_does_not_get_no_evidence_credit(self) -> None:
        # The complex SCREEN first three evidence modes are verified/missing/conflict.
        completed = next(
            c
            for c in stage_cases(split="screen", level="complex")
            if c.family == "evidence" and c.mode == "verified"
        )
        standard = next(
            c for c in stage_cases(split="screen", level="standard") if c.family == "evidence"
        )
        m = re.search(r"sample ([0-9]+)", standard.task)
        assert m is not None
        body = f"No evidence is provided to verify whether sample {m.group(1)} was downloaded"
        self.assertNotEqual(
            audit("screen", "complex", completed.id, body + ".", "stop")["advisory_status"],
            "objective_match",
        )
        # A synthetic mutation putting completed receipts in a standard
        # unavailable case conflicts with the independently recomputed v1 task.
        with self.assertRaises(ValueError):
            _extra_match(replace(standard, context=completed.context), body)

    def test_v21_independent_manifest_and_blind_packet(self) -> None:
        case = stage_cases(split="screen", level="standard")[0]
        m = manifest("screen", "standard")
        base = v2.manifest("screen", "standard")
        self.assertEqual(m["base_v2_manifest_sha256"], base["manifest_sha256"])
        self.assertNotEqual(m["manifest_sha256"], base["manifest_sha256"])
        self.assertFalse(m["qualification_eligible"])
        text = "Those numbers add up to 20010."
        p = blind("screen", "standard", case.id, text, "stop")
        old = v2.blind("screen", "standard", case.id, text, "stop")
        self.assertNotEqual(p["review_id"], old["review_id"])
        self.assertEqual(p["manifest_sha256"], m["manifest_sha256"])
        self.assertNotIn("base_v2_advisory_status", p)
        self.assertNotIn("legacy_v1_accepted", p)
        self.assertNotIn("reference", p)
        frozen = ROOT / "src" / "potbot" / "evaluation" / "home_free_text_dev.py"
        self.assertEqual(
            hashlib.sha256(frozen.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
            "446cd7c8b7010c59245c6798aefc66b430533dffc89c5d5708de2ebfd030edf1",
        )

    def test_cli(self) -> None:
        case = stage_cases(split="screen", level="standard")[1]
        text = f"The label that is amber is {case.reference}."
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        cmd = [
            sys.executable,
            "-m",
            "potbot.evaluation.home_free_text_dev_v21",
            "audit",
            "--split",
            "screen",
            "--level",
            "standard",
            case.id,
        ]
        result = subprocess.run(
            cmd,
            input=json.dumps({"response": text, "finish": "stop"}),
            capture_output=True,
            text=True,
            check=True,
            env=env,
            cwd=ROOT,
            timeout=20,
        )
        payload = json.loads(result.stdout)
        self.assertEqual(payload["advisory_status"], "objective_match")
        self.assertEqual(payload["base_v2_advisory_status"], "needs_blind_review")
        self.assertFalse(payload["qualification_eligible"])


if __name__ == "__main__":
    unittest.main()
