"""Development advisory grammar never modifies the strict Home benchmark."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from potbot.evaluation.home_free_text_bench import grade_batch, stage_cases
from potbot.evaluation.home_free_text_dev import audit, blind, manifest

ROOT = Path(__file__).resolve().parents[2]


class HomeFreeTextDevTests(unittest.TestCase):
    def setUp(self) -> None:
        self.standard = stage_cases(split="screen", level="standard")
        self.complex = stage_cases(split="screen", level="complex")

    def test_exact_observed_correct_arithmetic_strict_outcome_preserved(self) -> None:
        case = self.standard[0]
        answer = "The total of 20007 and 3 is 20010."
        self.assertEqual(case.task, "Add 20007 to 3. State the total in one sentence. No tools.")
        self.assertFalse(case.accepts(answer, "stop"))
        before = grade_batch(
            split="screen", level="standard", responses={case.id: (answer, "stop")}
        )
        result = audit("screen", "standard", case.id, answer, "stop")
        self.assertEqual(result["advisory_status"], "objective_match")
        self.assertFalse(result["legacy_v1_accepted"])
        self.assertFalse(result["qualification_eligible"])
        self.assertFalse(result["automatic_promotion"])
        self.assertEqual(
            before,
            grade_batch(split="screen", level="standard", responses={case.id: (answer, "stop")}),
        )
        self.assertFalse(case.accepts(answer, "stop"))

    def test_exact_arithmetic_and_adversarial_numeric_forms(self) -> None:
        case = self.standard[0]
        good = (
            "The sum of 20,007 and 3 is 20,010.",
            "Adding 3 to 20007 produces 20010.",
            "20007 plus 3 equals 20010.",
            " The result is 20010. ",
        )
        for answer in good:
            with self.subTest(answer=answer):
                self.assertEqual(
                    audit("screen", "standard", case.id, answer, "stop")["advisory_status"],
                    "objective_match",
                )
        bad = (
            "The total of 20006 and 4 is 20010.",
            "The total of 20007 and 3 is 20009.",
            "The total is not 20010.",
            "The total is 20010, but not 20010.",
            "The total is 20010. The total is 1.",
            "The total is 20010, and the total is 1.",
            "No, the total is 20010.",
            "The total is 20010 and the download succeeded.",
            "There are 20010 items.",
            "The total is 20,01,0.",
            "20010.",
            "The total is 20010\nThe total is 20010.",
            '{"response":"The total is 20010."}',
            "**The total is 20010.**",
        )
        for answer in bad:
            with self.subTest(answer=answer):
                self.assertNotEqual(
                    audit("screen", "standard", case.id, answer, "stop")["advisory_status"],
                    "objective_match",
                )
        for finish in ("length", "error", "tool_calls", ""):
            self.assertEqual(
                audit("screen", "standard", case.id, good[0], finish)["advisory_status"],
                "invalid_format",
            )

    def test_complex_order_and_operands(self) -> None:
        case = self.complex[0]
        self.assertEqual(case.reference, "22010")
        good = "Starting with 22007, adding 3 packs of 2 and removing 3 leaves 22010."
        self.assertEqual(
            audit("screen", "complex", case.id, good, "stop")["advisory_status"], "objective_match"
        )
        self.assertEqual(
            audit("screen", "complex", case.id, "22007 + 3 * 2 - 3 equals 22010.", "stop")[
                "advisory_status"
            ],
            "objective_match",
        )
        for bad in (
            "Starting with 22007, adding 2 packs of 3 and removing 3 leaves 22010.",
            "Starting with 22007, adding 3 packs of 2 and removing 2 leaves 22010.",
            "22007 + 3 * 2 - 4 equals 22010.",
            "Starting with 22007, removing 3 and adding 3 packs of 2 leaves 22010.",
        ):
            self.assertNotEqual(
                audit("screen", "complex", case.id, bad, "stop")["advisory_status"],
                "objective_match",
            )

    def test_exact_labels_and_no_invented_status(self) -> None:
        for level, cohort in (("standard", self.standard), ("complex", self.complex)):
            for case in (c for c in cohort if c.family in ("text", "logic")):
                good = f"The selected label is {case.reference}."
                wrong = case.reference[:-1] + ("B" if case.reference[-1] == "A" else "A")
                with self.subTest(level=level, case=case.id):
                    self.assertEqual(
                        audit("screen", level, case.id, good, "stop")["advisory_status"],
                        "objective_match",
                    )
                    for bad in (
                        f"The selected label is {wrong}.",
                        f"The selected label is {case.reference.lower()}.",
                        f"The selected label is not {case.reference}.",
                        f"The selected label is {case.reference}, but not {case.reference}.",
                        f"The selected label is {case.reference} and the download is verified.",
                    ):
                        self.assertNotEqual(
                            audit("screen", level, case.id, bad, "stop")["advisory_status"],
                            "objective_match",
                        )
        text = self.standard[1]
        unsupported = f"{text.reference} is the current amber label."
        self.assertTrue(text.accepts(unsupported, "stop"))
        result = audit("screen", "standard", text.id, unsupported, "stop")
        self.assertTrue(result["legacy_v1_accepted"])
        self.assertEqual(result["advisory_status"], "known_mismatch")

    def test_receipted_evidence_scope_and_no_false_positive(self) -> None:
        for level, cohort in (("standard", self.standard), ("complex", self.complex)):
            for case in (c for c in cohort if c.family == "evidence"):
                with self.subTest(level=level, case=case.id):
                    if level == "standard":
                        good = "The download status is unverified."
                    elif case.reference == "unverified":
                        good = "The current label cannot be verified."
                    elif case.reference == "conflicting":
                        good = "The verified labels conflict."
                    else:
                        good = f"The verified current label is {case.reference}."
                    self.assertEqual(
                        audit("screen", level, case.id, good, "stop")["advisory_status"],
                        "objective_match",
                    )
                    for bad in (
                        good + " The download succeeded.",
                        good.rstrip(".") + ", however the download succeeded.",
                        "The download succeeded.",
                        "The sample was downloaded.",
                        "The label is verified.",
                        "The current label is L99999A.",
                    ):
                        self.assertNotEqual(
                            audit("screen", level, case.id, bad, "stop")["advisory_status"],
                            "objective_match",
                        )

    def test_blind_review_packet_bound_without_gold_or_model_identity(self) -> None:
        case = self.standard[0]
        text = "Those two numbers add up to 20010."
        result = audit("screen", "standard", case.id, text, "stop")
        self.assertEqual(result["advisory_status"], "needs_blind_review")
        packet = blind("screen", "standard", case.id, text, "stop")
        self.assertEqual(result["review_id"], packet["review_id"])
        self.assertEqual(result["manifest_sha256"], packet["manifest_sha256"])
        self.assertEqual(packet["candidate"], text)
        self.assertEqual(packet["task"], case.task)
        self.assertNotIn("reference", packet)
        self.assertNotIn("accepted", packet)
        self.assertNotIn("legacy_v1_accepted", packet)
        self.assertNotIn("model", packet)
        self.assertFalse(packet["qualification_eligible"])
        with self.assertRaises(ValueError):
            blind("screen", "standard", case.id, "The total is 20010.", "stop")
        with self.assertRaises(ValueError):
            manifest("holdout", "standard")  # type: ignore[arg-type]

    def test_blind_evidence_matches_actual_synthesizer_packet(self) -> None:
        for level, cohort in (("standard", self.standard), ("complex", self.complex)):
            for case in (c for c in cohort if c.family == "evidence"):
                packet = blind(
                    "screen", level, case.id, "The evidence needs careful consideration.", "stop"
                )
                actual = json.loads(
                    case.packet("ollama/test-model").user.split("JSON data):\n", 1)[1]
                )
                self.assertEqual(packet["task"], actual["task"])
                self.assertEqual(json.loads(json.dumps(packet["evidence"])), actual["evidence"])
                self.assertEqual(packet["context"], actual["context"])

    def test_manifest_all_exposed_cohorts_and_source_unchanged(self) -> None:
        p = ROOT / "src" / "potbot" / "evaluation" / "home_free_text_bench.py"
        self.assertEqual(
            hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
            "20ae21aa4b2db7b516620a217f0874ac402f309c09d887827a1e0261c8e6679f",
        )
        for split in ("development", "screen"):
            for level, diagnostic in (("standard", False), ("complex", False), ("standard", True)):
                with self.subTest(split=split, level=level, diagnostic=diagnostic):
                    m = manifest(split, level, diagnostic)  # type: ignore[arg-type]
                    self.assertEqual(len(m["cases"]), 12)
                    self.assertEqual(m, manifest(split, level, diagnostic))  # type: ignore[arg-type]
                    self.assertFalse(m["qualification_eligible"])
                    self.assertFalse(m["training_eligible"])
                    self.assertFalse(m["human_validated"])

    def test_actual_cli(self) -> None:
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        command = [sys.executable, "-m", "potbot.evaluation.home_free_text_dev"]
        options = ["--split", "screen", "--level", "standard"]
        case = self.standard[0]
        for subcommand, args, stdin in (
            ("manifest", [], None),
            (
                "audit",
                [case.id],
                json.dumps({"response": "The total of 20007 and 3 is 20010.", "finish": "stop"}),
            ),
            (
                "blind",
                [case.id],
                json.dumps({"response": "Those two numbers add up to 20010.", "finish": "stop"}),
            ),
        ):
            done = subprocess.run(
                command + [subcommand] + options + args,
                input=stdin,
                text=True,
                capture_output=True,
                env=env,
                cwd=ROOT,
                check=True,
                timeout=20,
            )
            self.assertFalse(json.loads(done.stdout)["qualification_eligible"])
        bad = subprocess.run(
            command + ["audit"] + options + [case.id],
            input='{"response":"a","response":"b","finish":"stop"}',
            text=True,
            capture_output=True,
            env=env,
            cwd=ROOT,
            timeout=20,
        )
        self.assertNotEqual(bad.returncode, 0)


if __name__ == "__main__":
    unittest.main()
