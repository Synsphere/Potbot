"""Actual scoped cloud artifact-backed creator record; no model invocation."""

import copy
import unittest

from potbot.evaluation import cloud_stateful_creator_catalogue as c
from potbot.evaluation.offline_model_qualifications import coverage, load_catalogue


class CloudStatefulCreatorTests(unittest.TestCase):
    def setUp(self):
        self.record, self.row = c.load_bundled_cloud_stateful_quality()

    def test_exact_profile_only(self):
        self.assertEqual(c.cloud_stateful_catalogue_entry(self.record), self.row)
        self.assertEqual((self.row["passed"], self.row["case_count"]), (110, 110))
        target = self.row["runtime"]["target"]
        quality = c.exact_cloud_stateful_quality(target, scope=c.SCOPE, difficulty="standard")
        self.assertTrue(quality["quality_eligible"])
        for k in (
            "operator_qualification_required",
            "availability_checked",
            "live_admission_granted",
            "external_action_authority_granted",
        ):
            self.assertFalse(quality[k])
        for scope, tier in (
            ("semantic_paraphrase_generation", "standard"),
            (c.SCOPE, "complex"),
            (
                "bytefables-stateful-feasibility-preserving-controlled-rewrite-selection/1",
                "standard",
            ),
        ):
            self.assertIsNone(c.exact_cloud_stateful_quality(target, scope=scope, difficulty=tier))
        for k, v in (
            ("device", "gpu"),
            ("threads", 8),
            ("runtime_release", "different"),
            ("native_completion_timeout_s", 90),
            ("model_sha256", "0" * 64),
        ):
            bad = copy.deepcopy(target)
            bad["profile"][k] = v
            self.assertIsNone(
                c.exact_cloud_stateful_quality(bad, scope=c.SCOPE, difficulty="standard")
            )

    def test_fail_closed_evidence_and_catalogue(self):
        for mutate in (
            lambda x: x["aggregate"].update(groups_passed=109),
            lambda x: x["aggregate"].update(unrestricted_paraphrase_qualified=True),
            lambda x: x["final"].update(signature_hex="00" * 64),
            lambda x: x["conditional_ack"]["statement"].update(suffix_start_group=95),
            lambda x: x["final"]["statement"]["group_records"].pop(),
            lambda x: x["manifest"].update(observer_public_key="00" * 32),
        ):
            bad = copy.deepcopy(self.record)
            mutate(bad)
            with self.assertRaises(ValueError):
                c.cloud_stateful_catalogue_entry(bad)
        with self.assertRaises(ValueError):
            c.load_bundled_cloud_stateful_quality([])
        bad = copy.deepcopy(load_catalogue())
        next(r for r in bad if r["role"] == c.ROLE)["scope"] = "unrestricted"
        with self.assertRaises(ValueError):
            c.load_bundled_cloud_stateful_quality(bad)

    def test_matrix_scope_and_package(self):
        rows = {
            (r["role"], r["difficulty"]): r
            for r in coverage(load_catalogue(), expanded=True)["cells"]
        }
        cell = rows[c.ROLE, "standard"]
        self.assertEqual(cell["formal_status"], "creator_reviewed_exact_profile")
        self.assertEqual(cell["qualifications"][0]["model"], "qwen3:4b-q5_K_M")
        self.assertFalse(cell["production_qualified"])
        self.assertEqual(cell["live_admission"], "separate_required")
        self.assertFalse(rows[c.ROLE, "simple"]["qualifications"])
        self.assertFalse(rows[c.ROLE, "complex"]["qualifications"])
        self.assertFalse(rows["semantic_paraphrase_generation", "standard"]["qualifications"])
        c.verify_cloud_stateful_sources()
        self.assertIn(c.EVIDENCE_FILE, c.release_resource_names(qualified=True))
        exec(c.release_smoke_code(qualified=True))
        with self.assertRaises(AssertionError):
            exec(c.release_smoke_code(qualified=False))
