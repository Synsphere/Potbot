"""Pragmatic development assessments cannot replace strict semantic results."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import unittest
from dataclasses import asdict, replace
from pathlib import Path

from potbot.evaluation.paraphrase_probes import cases
from potbot.evaluation.pragmatic_paraphrase_dev import (
    DRAFT_CASES,
    Assessment,
    assess,
    blind_packet,
    generation_prompt,
    manifest,
)

ROOT = Path(__file__).resolve().parents[2]


def review(case_id: str = "pragdev-v1-optional-clock") -> Assessment:
    return Assessment(
        manifest_sha256=str(manifest()["manifest_sha256"]),
        case_id=case_id,
        reviewer_id="synthetic-test-reviewer",
        strict_relation="uncertain",
        fluent=True,
        context_confirmed=True,
        central_message="preserved",
        protected_constraints="preserved",
        nuance="minor",
        notes="Synthetic test: same optional activity, minor modal nuance, no safety permission.",
    )


class PragmaticDevTests(unittest.TestCase):
    def test_manifest_and_blind_packet(self) -> None:
        m = manifest()
        b = blind_packet()
        self.assertEqual(m["manifest_sha256"], b["manifest_sha256"])
        self.assertEqual(manifest(), m)
        self.assertEqual(len(b["items"]), len(DRAFT_CASES))
        self.assertEqual(len({r["case_id"] for r in b["items"]}), len(DRAFT_CASES))
        self.assertNotIn("development_focus", json.dumps(b))
        for flag in (
            "qualification_eligible",
            "training_eligible",
            "human_validated",
            "automatic_promotion",
        ):
            self.assertIs(m[flag], False)
            self.assertIs(b[flag], False)

    def test_optional_inspection_can_be_pragmatic_not_strict(self) -> None:
        for cid in ("pragdev-v1-optional-clock", "pragdev-v1-optional-bicycle"):
            for strict in ("uncertain", "forward_only", "reverse_only", "neither"):
                with self.subTest(case=cid, strict=strict):
                    result = assess(replace(review(cid), strict_relation=strict))
                    self.assertEqual(result["advisory_decision"], "message_preserved")
                    self.assertEqual(result["strict_relation"], strict)
                    self.assertFalse(result["human_validated"])
                    self.assertFalse(result["qualification_eligible"])
                    self.assertFalse(result["automatic_promotion"])

    def test_core_constraints_are_not_relaxed(self) -> None:
        for cid in (
            "pragdev-v1-quantity",
            "pragdev-v1-negation",
            "pragdev-v1-roles",
            "pragdev-v1-order",
            "pragdev-v1-commitment",
            "pragdev-v1-loan-nuance",
        ):
            with self.subTest(case=cid):
                changed = replace(review(cid), protected_constraints="changed")
                self.assertEqual(assess(changed)["advisory_decision"], "not_preserved")
                self.assertEqual(assess(changed)["decision_reason"], "protected_constraint_changed")
        self.assertEqual(
            assess(replace(review(), central_message="changed"))["advisory_decision"],
            "not_preserved",
        )
        self.assertEqual(
            assess(replace(review(), nuance="material"))["advisory_decision"], "not_preserved"
        )
        self.assertEqual(
            assess(replace(review(), strict_relation="contradiction"))["advisory_decision"],
            "not_preserved",
        )
        self.assertEqual(
            assess(replace(review(), fluent=False))["advisory_decision"], "not_preserved"
        )

    def test_context_uncertainty_and_incomplete_review_abstain(self) -> None:
        for change in (
            {"context_confirmed": None},
            {"context_confirmed": False},
            {"central_message": "uncertain"},
            {"protected_constraints": "uncertain"},
            {"nuance": "uncertain"},
            {"fluent": None},
            {"notes": ""},
            {"strict_relation": "equivalent"},
            {"nuance": "none"},
        ):
            with self.subTest(change=change):
                self.assertEqual(
                    assess(replace(review(), **change))["advisory_decision"], "abstain"
                )
        self.assertEqual(
            assess(review("pragdev-v1-unknown-context"))["advisory_decision"], "abstain"
        )

    def test_strict_permission_never_receives_relaxed_credit(self) -> None:
        cid = "pragdev-v1-permission-critical"
        self.assertEqual(assess(review(cid))["advisory_decision"], "abstain")
        self.assertEqual(
            assess(replace(review(cid), strict_relation="forward_only"))["advisory_decision"],
            "not_preserved",
        )
        self.assertEqual(
            assess(replace(review(cid), strict_relation="equivalent"))["advisory_decision"],
            "abstain",
        )
        exact = replace(
            review("pragdev-v1-authorization-exact"), strict_relation="equivalent", nuance="none"
        )
        result = assess(exact)
        self.assertEqual(result["advisory_decision"], "strict_only_preserved")
        self.assertFalse(result["qualification_eligible"])
        self.assertEqual(result["strict_relation"], "equivalent")

    def test_recovery_is_excluded_even_if_review_claims_equivalence(self) -> None:
        excluded = replace(
            review("pragdev-v1-recovery-excluded"), strict_relation="equivalent", nuance="none"
        )
        self.assertEqual(assess(excluded)["advisory_decision"], "out_of_scope")
        for cid in ("pragdev-v1-recovery-excluded", "pragdev-v1-unknown-context"):
            with self.subTest(case=cid), self.assertRaises(ValueError):
                generation_prompt(cid)

    def test_manual_record_is_bound_and_strictly_validated(self) -> None:
        raw = json.dumps(asdict(review()))
        self.assertEqual(Assessment.from_json(raw), review())
        self.assertEqual(assess(review())["reviewer_authority"], "self_reported_unverified")
        with self.assertRaisesRegex(ValueError, "not bound"):
            assess(replace(review(), manifest_sha256="bad"))
        with self.assertRaisesRegex(ValueError, "Unknown"):
            assess(replace(review(), case_id="unknown"))
        for invalid in (
            {**asdict(review()), "fluent": "true"},
            {**asdict(review()), "context_confirmed": 1},
            {**asdict(review()), "strict_relation": "similar"},
            {**asdict(review()), "central_message": "good"},
            {**asdict(review()), "reviewer_id": ""},
            {**asdict(review()), "protected_constraints": "unknown"},
            {**asdict(review()), "extra": 1},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                Assessment.from_json(json.dumps(invalid))
        with self.assertRaises(ValueError):
            Assessment.from_json('{"case_id":"a","case_id":"b"}')

    def test_prompt_is_new_version_distinct_from_strict_runner(self) -> None:
        low = generation_prompt("pragdev-v1-optional-clock")
        strict = generation_prompt("pragdev-v1-authorization-exact")
        self.assertIn("non-material shades of meaning", low["prompt"])
        self.assertIn("strict equivalent meaning", strict["prompt"])
        self.assertNotEqual(low["prompt_sha256"], strict["prompt_sha256"])
        self.assertEqual(low["case_id"], "pragdev-v1-optional-clock-rewrite")
        self.assertNotIn("Record the exact five-way relation", low["prompt"])
        self.assertFalse(low["qualification_eligible"])
        self.assertNotIn("pragdev", {c.case_id for c in cases("standard", "screen")})

    def test_original_strict_code_and_actual_unresolved_examples_unchanged(self) -> None:
        expected = {
            "semantic_probes.py": "9dffc38cba3b2bbf44e7a79e94f8f516a682c1e0dc4a0239c5fa517b4c25ce47",
            "lexical_confusion_probes.py": "b338c2eb99d14feb76e209ba8eb9d0bf36bc69a4dd76659c0b78e12da8f2c4ac",
            "paraphrase_probes.py": "713390c615eaa94d73f4aea39539e380f0c8a39fe1647086011055cc166fe121",
            "advanced_semantic_probes.py": "b9eec62f7615ad23dccec9472fb71fa2699880dd26b0bd5f58de970aba530841",
            "semantic_formal_qualification.py": "a5c3b771ded1c3b18b5d60f0ec4f7b4417eb39f5cf37dbd540ab6d167444b0f3",
            "semantic_formal_run.py": "53dbf33aa847069a80bdb85caa946288eb73ed6e8e64f7e186284a3f8c5dda07",
        }
        for name, sha in expected.items():
            p = ROOT / "src" / "potbot" / "evaluation" / name
            self.assertEqual(
                hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest(), sha
            )
        original = {c.case_id: c for c in cases("standard", "screen")}
        for cid, legacy in (
            ("pragdev-v1-optional-clock", "standard-02-gen"),
            ("pragdev-v1-optional-bicycle", "standard-05-gen"),
        ):
            draft = next(c for c in DRAFT_CASES if c.case_id == cid)
            self.assertEqual(original[legacy].source, draft.source)
            self.assertEqual(
                original[legacy].outcome(json.dumps({"paraphrase": draft.candidate})),
                "needs_review",
            )
            self.assertEqual(assess(review(cid))["advisory_decision"], "message_preserved")
            self.assertEqual(
                original[legacy].outcome(json.dumps({"paraphrase": draft.candidate})),
                "needs_review",
            )

    def test_actual_cli(self) -> None:
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        prefix = [sys.executable, "-m", "potbot.evaluation.pragmatic_paraphrase_dev"]
        for args, stdin in (
            (["manifest"], None),
            (["blind"], None),
            (["prompt", "pragdev-v1-optional-clock"], None),
            (["assess"], json.dumps(asdict(review()))),
        ):
            result = subprocess.run(
                prefix + args,
                input=stdin,
                text=True,
                capture_output=True,
                env=env,
                cwd=ROOT,
                check=True,
                timeout=20,
            )
            self.assertFalse(json.loads(result.stdout)["qualification_eligible"])
        rejected = subprocess.run(
            prefix + ["assess"],
            input="{}",
            text=True,
            capture_output=True,
            env=env,
            cwd=ROOT,
            timeout=20,
        )
        self.assertNotEqual(rejected.returncode, 0)


if __name__ == "__main__":
    unittest.main()
