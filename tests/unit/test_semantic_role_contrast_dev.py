from __future__ import annotations

import json
import tempfile
import unittest
from collections import Counter, defaultdict
from pathlib import Path

from potbot.evaluation.advanced_semantic_probes import calibration_cases, narrative_cases
from potbot.evaluation.lexical_confusion_probes import lexical_cases
from potbot.evaluation.paraphrase_probes import TIERS, cases, normalize
from potbot.evaluation.semantic_probes import entailment_cases
from potbot.evaluation.semantic_role_contrast_dev import (
    REVERSE,
    VERSION,
    digest,
    documents,
    grade,
    main,
)


class RoleContrastDevelopmentTests(unittest.TestCase):
    def setUp(self) -> None:
        self.inference, self.gold, self.manifest = documents()
        self.refs = {row["case_id"]: row for row in self.gold["cases"]}
        self.good = {
            cid: json.dumps({"relation": row["relation"]}) for cid, row in self.refs.items()
        }

    def test_pinned_manifest_and_no_gold_fields_in_inputs(self) -> None:
        self.assertEqual(
            self.manifest["inference_sha256"],
            "1463790b0253bbd6954b53c1768709e5920e41f01e81c3df98028627e06c19c6",
        )
        self.assertEqual(
            self.manifest["gold_sha256"],
            "74531e0ab01fcffd27c17b65666e6ff1ff084c0b723f3ef54522a4992bf45ca6",
        )
        self.assertEqual(self.manifest["inference_sha256"], digest(self.inference))
        self.assertEqual(self.manifest["gold_sha256"], digest(self.gold))
        self.assertFalse(self.manifest["qualification_eligible"])
        self.assertFalse(self.manifest["human_validated"])
        self.assertFalse(self.manifest["training_eligible"])
        self.assertFalse(self.manifest["independent_rows"])
        self.assertEqual(self.manifest["family_groups"], 18)
        self.assertEqual(self.manifest["presentation_rows"], 36)
        self.assertEqual({x["case_id"] for x in self.inference["cases"]}, set(self.refs))
        for row in self.inference["cases"]:
            self.assertEqual(set(row), {"case_id", "a", "b", "prompt"})
            self.assertEqual(len(row["case_id"]), 64)
            self.assertNotIn(row["case_id"], row["prompt"])
            self.assertTrue(row["prompt"].endswith(f"A: {row['a']}\nB: {row['b']}"))

    def test_reverse_presentations_are_grouped_not_independent(self) -> None:
        by_id = {row["case_id"]: row for row in self.inference["cases"]}
        groups = defaultdict(dict)
        for ref in self.gold["cases"]:
            self.assertNotIn(ref["direction"], groups[ref["family_id"]])
            groups[ref["family_id"]][ref["direction"]] = ref
        self.assertEqual(len(groups), 18)
        self.assertEqual(
            Counter(refs[0]["category"] for refs in groups.values()),
            {
                "compatible_independent": 3,
                "homophone": 3,
                "explicit_contradiction": 3,
                "equivalence_control": 3,
                "specificity_forward": 3,
                "specificity_reverse": 3,
            },
        )
        self.assertEqual(
            Counter(ref["relation"] for ref in self.gold["cases"]),
            {
                "equivalent": 6,
                "forward_only": 6,
                "reverse_only": 6,
                "contradiction": 6,
                "neither": 12,
            },
        )
        distinct_sentences = set()
        for pair in groups.values():
            self.assertEqual(set(pair), {0, 1})
            a, b = pair[0], pair[1]
            self.assertEqual(b["relation"], REVERSE[a["relation"]])
            x, y = by_id[a["case_id"]], by_id[b["case_id"]]
            self.assertEqual((x["a"], x["b"]), (y["b"], y["a"]))
            for sentence in (x["a"], x["b"]):
                norm = normalize(sentence)
                self.assertNotIn(norm, distinct_sentences)
                distinct_sentences.add(norm)
        self.assertEqual(len(distinct_sentences), 36)

    def test_fresh_strings_against_existing_public_semantic_controls(self) -> None:
        prior = set()
        for tier in TIERS:
            for split in ("screen", "extended"):
                for factory in (entailment_cases, calibration_cases, lexical_cases):
                    for case in factory(tier, split):
                        prior.update((normalize(case.source), normalize(case.candidate)))
                for case in narrative_cases(tier, split):
                    prior.add(normalize(case.source))
                for case in cases(tier, split):
                    prior.update(
                        normalize(x) for x in (case.source, *case.positives, *case.negatives)
                    )
        actual = {normalize(x[k]) for x in self.inference["cases"] for k in ("a", "b")}
        self.assertFalse(actual & prior)

    def test_perfect_group_result_is_not_qualification(self) -> None:
        report = grade(self.good)
        self.assertEqual(report["presentation_outcomes"], {"correct": 36})
        self.assertEqual(report["family_groups_both_correct"], 18)
        self.assertEqual(report["family_groups_both_definite"], 18)
        self.assertEqual(report["family_groups_direction_consistent"], 18)
        self.assertEqual(report["false_equivalent"], 0)
        self.assertEqual(report["false_contradiction_on_neither"], 0)
        self.assertTrue(report["complete"])
        self.assertFalse(report["manifest"]["qualification_eligible"])

    def test_consistent_homophone_false_equivalence_is_not_correct(self) -> None:
        replies = dict(self.good)
        for cid, ref in self.refs.items():
            if ref["family_id"] == "rcf-004":
                replies[cid] = '{"relation":"equivalent"}'
        report = grade(replies)
        self.assertEqual(report["false_equivalent"], 2)
        self.assertEqual(report["per_category"]["homophone"], {"meaning_changed": 2, "correct": 4})
        self.assertEqual(report["family_groups_both_correct"], 17)
        self.assertEqual(report["family_groups_direction_consistent"], 18)

    def test_compatible_fact_false_contradiction_counted_separately(self) -> None:
        replies = dict(self.good)
        for cid, ref in self.refs.items():
            if ref["family_id"] == "rcf-001" and ref["direction"] == 0:
                replies[cid] = '{"relation":"contradiction"}'
        report = grade(replies)
        self.assertEqual(report["false_contradiction_on_neither"], 1)
        self.assertEqual(report["false_equivalent"], 0)
        self.assertEqual(report["family_groups_direction_consistent"], 17)
        self.assertEqual(report["family_groups_both_correct"], 17)

    def test_missing_abstention_and_invalid_envelope_remain_distinct(self) -> None:
        ids = list(self.refs)
        report = grade(
            {
                ids[0]: '{"relation":"uncertain"}',
                ids[1]: '{"relation":"neither","relation":"equivalent"}',
                ids[2]: '{"relation":"neither","extra":1}',
            }
        )
        self.assertEqual(
            report["presentation_outcomes"],
            {"needs_review": 1, "invalid_format": 2, "unscored": 33},
        )
        self.assertFalse(report["complete"])
        self.assertEqual(report["family_groups_both_correct"], 0)
        with self.assertRaises(ValueError):
            grade({"not-a-case": '{"relation":"equivalent"}'})

    def test_cli_export_exact_artifacts_and_refuses_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp) / "new"
            self.assertEqual(main(["export", str(p)]), 0)
            for name, expected in zip(
                ("inference.json", "gold.json", "manifest.json"), documents(), strict=True
            ):
                self.assertEqual(json.loads((p / name).read_text()), expected)
            with self.assertRaises(FileExistsError):
                main(["export", str(p)])
            duplicate = Path(temp) / "duplicate.json"
            cid = next(iter(self.refs))
            duplicate.write_text(f'{{"{cid}":"first","{cid}":"second"}}')
            with self.assertRaises(ValueError):
                main(["grade", str(duplicate)])

    def test_committed_artifacts_match_generator(self) -> None:
        p = (
            Path(__file__).resolve().parents[2]
            / "benchmarks"
            / "fixtures"
            / "semantic-role-contrast-dev-v1"
        )
        for name, expected in zip(
            ("inference.json", "gold.json", "manifest.json"), documents(), strict=True
        ):
            self.assertEqual(json.loads((p / name).read_text()), expected)
        self.assertEqual(self.manifest["schema"], VERSION + "/manifest")


if __name__ == "__main__":
    unittest.main()
