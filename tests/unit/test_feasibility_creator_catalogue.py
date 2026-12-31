"""Tests for the actual independently qualified scoped composite, not model inference."""

import copy
import unittest

from potbot.evaluation import feasibility_creator_catalogue as c
from potbot.evaluation.offline_model_qualifications import coverage, load_catalogue


class FeasibilityCreatorTests(unittest.TestCase):
    def setUp(self):
        self.record, self.row = c.load_bundled_feasibility_quality()

    def test_verified_bundled_record_and_exact_quality(self):
        self.assertEqual(c.feasibility_catalogue_entry(self.record), self.row)
        self.assertEqual((self.row["passed"], self.row["case_count"]), (110, 110))
        target = self.row["runtime"]["target"]
        quality = c.exact_feasibility_quality(target, scope=c.SCOPE, difficulty="standard")
        self.assertTrue(quality["quality_eligible"])
        self.assertTrue(quality["quality_guaranteed_by_deterministic_constraints"])
        self.assertFalse(quality["standalone_model_style_or_edit_qualified"])
        self.assertFalse(quality["operator_qualification_required"])
        self.assertFalse(quality["live_admission_granted"])
        self.assertFalse(quality["availability_checked"])
        self.assertFalse(quality["external_action_authority_granted"])
        self.assertIsNone(
            c.exact_feasibility_quality(
                target,
                scope="bytefables-stateful-controlled-rewrite-selection/1",
                difficulty="standard",
            )
        )
        self.assertIsNone(c.exact_feasibility_quality(target, scope=c.SCOPE, difficulty="complex"))
        for field in ("native_profile", "effective_profile", "presentation", "revision"):
            bad = copy.deepcopy(target)
            bad[field] = "changed"
            self.assertIsNone(
                c.exact_feasibility_quality(bad, scope=c.SCOPE, difficulty="standard")
            )

    def test_tampered_evidence_and_catalogue_fail_closed(self):
        for changed in (
            lambda x: x["aggregate"].update(groups_passed=109),
            lambda x: x["aggregate"].update(standalone_model_style_or_edit_qualified=True),
            lambda x: x["aggregate"].update(actual_native_singleton_attempts=0),
            lambda x: x["final"].update(signature_hex="00" * 64),
            lambda x: x["manifests"][2]["untouched_suffix_lineage"].update(
                first_untouched_index=150
            ),
            lambda x: x["acks"][1]["statement"].update(plan_sha256="0" * 64),
        ):
            bad = copy.deepcopy(self.record)
            changed(bad)
            with self.assertRaises(ValueError):
                c.feasibility_catalogue_entry(bad)
        with self.assertRaises(ValueError):
            c.load_bundled_feasibility_quality([])
        rows = load_catalogue()
        bad = copy.deepcopy(rows)
        next(r for r in bad if r["role"] == c.ROLE)["scope"] = "unrestricted paraphrase"
        with self.assertRaises(ValueError):
            c.load_bundled_feasibility_quality(bad)

    def test_exact_scoped_matrix_not_other_roles(self):
        cells = {
            (x["role"], x["difficulty"]): x
            for x in coverage(load_catalogue(), expanded=True)["cells"]
        }
        qualified = cells[c.ROLE, "standard"]
        self.assertEqual(qualified["formal_status"], "creator_reviewed_exact_composite_operational")
        self.assertEqual(qualified["status"], "scoped_offline_qualification")
        self.assertFalse(qualified["production_qualified"])
        self.assertEqual(qualified["live_admission"], "separate_required")
        self.assertEqual(
            cells["bytefables_stateful_controlled_rewrite_selection", "standard"]["qualifications"][
                0
            ]["model"],
            "qwen3:4b-q5_K_M",
        )
        self.assertFalse(cells[c.ROLE, "simple"]["qualifications"])
        self.assertFalse(cells[c.ROLE, "complex"]["qualifications"])

    def test_packaging_resource_and_smoke(self):
        c.verify_feasibility_sources()
        self.assertIn(c.EVIDENCE_FILE, c.release_resource_names(qualified=True))
        self.assertNotIn(c.EVIDENCE_FILE, c.release_resource_names(qualified=False))
        exec(c.release_smoke_code(qualified=True))
        with self.assertRaises(AssertionError):
            exec(c.release_smoke_code(qualified=False))


if __name__ == "__main__":
    unittest.main()
