"""The opt-in development audit cannot alter historical scores or qualification."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import unittest
from dataclasses import asdict
from pathlib import Path

from potbot.evaluation.advanced_semantic_probes import calibration_cases, narrative_cases
from potbot.evaluation.lexical_confusion_probes import lexical_cases
from potbot.evaluation.paraphrase_probes import TIERS, cases
from potbot.evaluation.semantic_dev_rubric import (
    DRAFT_CASES,
    DRAFT_VARIANTS,
    audit_reply,
    blind_review_packet,
    generation_prompt,
    manifest,
)
from potbot.evaluation.semantic_probes import entailment_cases

ROOT = Path(__file__).resolve().parents[2]


def digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


class SemanticDevRubricTests(unittest.TestCase):
    def test_legacy_suite_bytes_are_unchanged(self) -> None:
        """Canonical full manifests at da3e6d4, not a sample of selected cases."""
        fixtures = (
            (cases, 252, "43aefc989b3a7c746d3c46c7797e4c0180b9de1dccf760117bafb0c275ed6daa"),
            (
                entailment_cases,
                90,
                "25d897e7ad9e41a966c1cd19ef2cb5add5012e1f764c7314989cac749055a63d",
            ),
            (lexical_cases, 60, "8f150d22ac1cca9028228fe8c05977b83832250a660f5ac573d5341b70cf1846"),
            (
                calibration_cases,
                90,
                "1f8a3a51d1a0ceba08574c28d037bf6167df18dbaa6e7b8591b425871ceec4f5",
            ),
            (
                narrative_cases,
                18,
                "c4d5519362a8509cb8324e6a670a0f1cf6458c5fb1577318c2104a1344fd2851",
            ),
        )
        for factory, count, expected in fixtures:
            with self.subTest(factory=factory.__name__):
                rows = [
                    asdict(c) for t in TIERS for s in ("screen", "extended") for c in factory(t, s)
                ]
                self.assertEqual(len(rows), count)
                self.assertEqual(digest(rows), expected)

    def test_legacy_grader_and_formal_gate_source_bytes_unchanged(self) -> None:
        expected = {
            "semantic_probes.py": "9dffc38cba3b2bbf44e7a79e94f8f516a682c1e0dc4a0239c5fa517b4c25ce47",
            "lexical_confusion_probes.py": "b338c2eb99d14feb76e209ba8eb9d0bf36bc69a4dd76659c0b78e12da8f2c4ac",
            "paraphrase_probes.py": "713390c615eaa94d73f4aea39539e380f0c8a39fe1647086011055cc166fe121",
            "advanced_semantic_probes.py": "b9eec62f7615ad23dccec9472fb71fa2699880dd26b0bd5f58de970aba530841",
            "semantic_formal_qualification.py": "a5c3b771ded1c3b18b5d60f0ec4f7b4417eb39f5cf37dbd540ab6d167444b0f3",
            "semantic_formal_run.py": "53dbf33aa847069a80bdb85caa946288eb73ed6e8e64f7e186284a3f8c5dda07",
        }
        for name, sha in expected.items():
            with self.subTest(name=name):
                p = ROOT / "src" / "potbot" / "evaluation" / name
                # Normalize CRLF checkout conversion, but no non-newline changes.
                self.assertEqual(
                    hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest(), sha
                )

    def test_manifest_and_blind_packet_pending_only(self) -> None:
        m = manifest()
        body = {k: v for k, v in m.items() if k != "manifest_sha256"}
        self.assertEqual(m["manifest_sha256"], digest(body))
        self.assertEqual(m, manifest())
        self.assertFalse(m["human_validated"])
        self.assertFalse(m["qualification_eligible"])
        self.assertFalse(m["training_eligible"])
        packet = blind_review_packet()
        self.assertEqual(packet["manifest_sha256"], m["manifest_sha256"])
        self.assertEqual(
            len(packet["items"]), len(DRAFT_CASES) + sum(map(len, DRAFT_VARIANTS.values()))
        )
        self.assertEqual(len({row["case_id"] for row in packet["items"]}), len(packet["items"]))
        for row in packet["items"]:
            self.assertEqual(set(row), {"case_id", "context", "source", "candidate", "prompt"})
        self.assertNotIn("provisional_relation", json.dumps(packet))
        self.assertNotIn("rationale", json.dumps(packet))

    def test_exact_draft_variants_remain_pending_not_correct(self) -> None:
        for cid, variants in DRAFT_VARIANTS.items():
            for v in variants:
                with self.subTest(case=cid, variant=v):
                    result = audit_reply(cid, json.dumps({"paraphrase": v}))
                    self.assertEqual(result["legacy_outcome"], "needs_review")
                    self.assertEqual(
                        result["advisory_status"], "draft_variant_match_needs_human_review"
                    )
                    self.assertFalse(result["human_validated"])
                    self.assertFalse(result["qualification_eligible"])

    def test_does_not_relabel_semantic_or_format_failures(self) -> None:
        checks = [
            (
                "simple-04-gen",
                '{"paraphrase":"Basil received the kettle from Gwen."}',
                "needs_review",
                "novel_needs_human_review",
            ),
            (
                "complex-02-gen",
                '{"paraphrase":"Dara inspected all crates except the blue one."}',
                "needs_review",
                "novel_needs_human_review",
            ),
            (
                "complex-04-gen",
                '{"paraphrase":"Dara stated that Hugo could have misplaced the kettle."}',
                "needs_review",
                "novel_needs_human_review",
            ),
            (
                "standard-02-gen",
                '{"paraphrase":"Dara might inspect the clock, but is not obligated to."}',
                "needs_review",
                "novel_needs_human_review",
            ),
            (
                "simple-02-gen",
                '{"paraphrase":"Basil failed to locate the kettle."}',
                "needs_review",
                "novel_needs_human_review",
            ),
            (
                "standard-00-gen",
                '{"paraphrase":"Basil needs exactly 6 batteries."}',
                "meaning_changed",
                "legacy_meaning_changed",
            ),
            (
                "standard-00-gen",
                '{"paraphrase":"Basil needs 6 or more batteries."}',
                "correct",
                "legacy_correct",
            ),
            (
                "standard-00-gen",
                '{"paraphrase":"Basil needs at least 6 batteries."}',
                "copied",
                "legacy_copied",
            ),
            (
                "standard-00-gen",
                "A: Basil requires at least six batteries.",
                "invalid_format",
                "legacy_invalid_format",
            ),
            (
                "standard-00-gen",
                '{"paraphrase":"Basil requires at least six batteries.","x":1}',
                "invalid_format",
                "legacy_invalid_format",
            ),
            (
                "standard-00-gen",
                '{"paraphrase":"A","paraphrase":"B"}',
                "invalid_format",
                "legacy_invalid_format",
            ),
            (
                "lex-standard-1-0",
                '{"relation":"equivalent"}',
                "meaning_changed",
                "legacy_mismatch_flagged_for_human_review",
            ),
            (
                "lex-standard-1-0",
                '{"relation":"uncertain"}',
                "needs_review",
                "uncertain_needs_human_review",
            ),
        ]
        for cid, reply, old, status in checks:
            with self.subTest(case=cid, reply=reply):
                result = audit_reply(cid, reply)
                self.assertEqual(result["legacy_outcome"], old)
                self.assertEqual(result["advisory_status"], status)
                self.assertFalse(result["qualification_eligible"])
                self.assertEqual(result["reply_sha256"], digest(reply))

    def test_draft_reference_label_is_not_gold(self) -> None:
        for case in DRAFT_CASES:
            with self.subTest(case=case.case_id):
                response = json.dumps({"relation": case.provisional_relation})
                result = audit_reply(case.case_id, response)
                self.assertIsNone(result["legacy_outcome"])
                self.assertFalse(result["human_validated"])
                self.assertEqual(
                    result["advisory_status"], "draft_reference_match_needs_human_review"
                )
                other = "neither" if case.provisional_relation != "neither" else "equivalent"
                self.assertEqual(
                    audit_reply(case.case_id, json.dumps({"relation": other}))["advisory_status"],
                    "draft_reference_mismatch_needs_human_review",
                )

    def test_draft_prompt_is_new_id_and_context(self) -> None:
        result = generation_prompt("standard-02-gen")
        self.assertEqual(result["case_id"], "semdev-v2-rewrite-standard-02-gen")
        self.assertEqual(result["derived_from_legacy_id"], "standard-02-gen")
        self.assertIn("permission, not capability", result["prompt"])
        self.assertEqual(result["prompt_sha256"], digest(result["prompt"]))
        self.assertFalse(result["qualification_eligible"])
        with self.assertRaises(ValueError):
            generation_prompt("standard-02-rec")
        with self.assertRaises(ValueError):
            audit_reply("unrecognized", "{}")

    def test_cli_entry_point(self) -> None:
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        command = [sys.executable, "-m", "potbot.evaluation.semantic_dev_rubric"]
        for args, stdin in [
            (["manifest"], None),
            (["blind"], None),
            (["prompt", "complex-02-gen"], None),
            (
                ["audit", "standard-00-gen"],
                '{"paraphrase":"Basil requires at least six batteries."}',
            ),
        ]:
            with self.subTest(args=args):
                done = subprocess.run(
                    command + args,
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
            command + ["audit", "bad-id"],
            input="{}",
            text=True,
            capture_output=True,
            env=env,
            cwd=ROOT,
            timeout=20,
        )
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("Unknown semantic case ID", bad.stderr)


if __name__ == "__main__":
    unittest.main()
