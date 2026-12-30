"""Static public qualification projection; no provider installation required."""

import ast
import copy
import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from potbot.evaluation.offline_model_qualifications import coverage, load_catalogue
from scripts.generate_qualification_pages import (
    CATALOGUE,
    OUTPUTS,
    build,
    public_matrix,
    render_html,
)


class QualificationPagesTests(unittest.TestCase):
    revision = "a" * 40

    def test_every_identified_role_and_record_is_projected_once(self):
        records = load_catalogue(CATALOGUE)
        expected = coverage(records, expanded=True)
        payload = public_matrix(CATALOGUE, self.revision)
        self.assertEqual(payload["cell_count"], expected["cell_count"])
        self.assertEqual(payload["covered_cells"], expected["cells_with_scoped_qualification"])
        self.assertEqual(payload["gaps"], expected["gaps"])
        self.assertEqual(payload["qualified_configurations"], len(records))
        observed = [(c["role"], c["difficulty"]) for c in payload["cells"]]
        self.assertEqual(observed, [(c["role"], c["difficulty"]) for c in expected["cells"]])
        self.assertEqual(sum(len(c["qualifications"]) for c in payload["cells"]), len(records))
        self.assertTrue(all(c["live_admission"] == "separate_required" for c in payload["cells"]))

    def test_all_artifacts_and_public_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site"
            payload = build(out, CATALOGUE, self.revision)
            self.assertEqual({p.name for p in out.iterdir()}, OUTPUTS)
            self.assertEqual(json.loads((out / "qualification-matrix.json").read_bytes()), payload)
            html = (out / "index.html").read_text(encoding="utf-8")
            self.assertEqual(html.count("data-role-row"), payload["role_count"])
            self.assertEqual(html.count("data-cell data-difficulty="), payload["cell_count"])
            self.assertEqual(html.count('class="qualification"'), len(load_catalogue(CATALOGUE)))
            self.assertEqual(html.count("No qualifying configuration recorded"), payload["gaps"])
            selector = payload["new_scope_strict_qualified_cells"]
            self.assertIn(selector, (2, 3))
            self.assertEqual(payload["gaps"], 30 - selector)
            self.assertEqual(payload["legacy_expanded_coverage"], {"covered": 90, "total": 90})
            self.assertEqual(payload["eligible_cell_count"], 120)
            self.assertEqual(payload["excluded_cell_count"], 18)
            self.assertEqual(payload["advisory_cells"], 29 - selector)
            self.assertIn(f"{90 + selector}/120", html)
            self.assertIn("90/90", html)
            self.assertIn("draft_not_tiered".replace("_", " "), html)
            self.assertIn("Offline evidence, not live permission", html)
            for c in payload["cells"]:
                for q in c["qualifications"]:
                    self.assertNotIn("runtime", q)
                    self.assertNotIn("source_sha256", q)
                    self.assertEqual(len(q["configuration_sha256"]), 64)
            (out / "private.txt").write_text("private", encoding="utf-8")
            with self.assertRaises(ValueError):
                build(out, CATALOGUE, self.revision)

    def test_sparse_catalogue_still_renders_gap(self):
        value = json.loads(CATALOGUE.read_bytes())
        value["entries"] = [
            r
            for r in value["entries"]
            if (r["role"], r["difficulty"]) != ("classification", "simple")
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalogue.json"
            path.write_text(json.dumps(value), encoding="utf-8")
            payload = public_matrix(path, self.revision)
            self.assertEqual(payload["gaps"], 31 - payload["new_scope_strict_qualified_cells"])
            self.assertEqual(render_html(payload).count("No qualifying configuration recorded"), payload["gaps"])

    def test_new_scopes_are_distinct_never_implicitly_qualified(self):
        payload = public_matrix(CATALOGUE, self.revision)
        rows = {(c["role"], c["difficulty"]): c for c in payload["cells"]}
        new = [c for c in rows.values() if c["role_kind"] == "benchmark_scope"]
        self.assertEqual(len(new), 48)
        selector = rows["bytefables_controlled_rewrite_selection", "standard"]
        feasibility = rows["bytefables_feasibility_preserving_rewrite_selection", "standard"]
        self.assertEqual(feasibility["formal_status"], "creator_reviewed_exact_composite_operational")
        self.assertEqual(feasibility["qualifications"][0]["passed"],110)
        self.assertEqual(feasibility["planned_cases"]["formal_attempts"],330)
        stateful = rows["bytefables_stateful_controlled_rewrite_selection", "standard"]
        qualified = int(bool(selector["qualifications"])) + 2
        self.assertTrue(all(not c["production_qualified"] for c in new))
        self.assertTrue(all(not c["qualifications"] for c in new if c is not selector and c is not feasibility and c is not stateful))
        self.assertEqual(payload["new_scope_strict_qualified_cells"], qualified)
        self.assertEqual(payload["new_scope_unqualified_cells"], 30-qualified)
        self.assertEqual(payload["new_scope_without_advisory_cells"], 1)
        self.assertEqual(selector["planned_cases"]["formal_attempts"], 330)
        stateful = rows["bytefables_stateful_controlled_rewrite_selection", "standard"]
        self.assertEqual(stateful["qualifications"][0]["model"], "qwen3:4b-q5_K_M")
        self.assertEqual(stateful["formal_status"], "creator_reviewed_exact_profile")
        self.assertEqual(stateful["planned_cases"]["development_attempts"], 36)
        self.assertFalse(selector["development_evidence"]["qualification"])
        self.assertEqual(selector["development_evidence"]["correct"], 92)
        self.assertEqual(rows["bytefables_controlled_rewrite_selection", "simple"]["status"], "not_applicable")
        self.assertEqual(rows["bytefables_controlled_rewrite_selection", "complex"]["status"], "not_applicable")
        self.assertFalse(payload["production_admission_checked"])
        self.assertEqual(rows["home_native_free_text_synthesis", "simple"]["status"], "unreachable")
        self.assertEqual(rows["home_native_free_text_synthesis", "standard"]["horizon"], 110)
        self.assertEqual(rows["home_native_free_text_synthesis", "complex"]["horizon"], 53)
        self.assertEqual(
            rows["home_native_free_text_synthesis", "complex"]["status"], "unqualified"
        )
        self.assertEqual(
            rows["home_native_free_text_synthesis", "standard"]["development_evidence"]["correct"],
            5,
        )
        for role in ("semantic_paraphrase_generation", "semantic_paraphrase_recognition"):
            self.assertEqual(rows[role, "simple"]["planned_cases"]["screen"], 6)
            self.assertEqual(
                rows[role, "complex"]["formal_status"], "human_authenticated_holdout_pending"
            )
        for role in (
            "bytefables_clause_diversity",
            "bytefables_story_diversity",
            "bytefables_clause_repeat",
            "bytefables_story_repeat",
        ):
            self.assertEqual(rows[role, "simple"]["status"], "not_applicable")
            self.assertEqual(rows[role, "complex"]["status"], "not_applicable")
            self.assertEqual(rows[role, "standard"]["planned_cases"]["screen"], 48)
        for tier in ("simple", "standard", "complex"):
            self.assertEqual(rows["pragmatic_paraphrase", tier]["status"], "draft_not_tiered")
            self.assertEqual(
                rows["pragmatic_paraphrase", tier]["planned_cases"][
                    "untiered_total_exposed_draft_cases"
                ],
                14,
            )

    def test_later_catalogue_row_cannot_auto_qualify_benchmark_scope(self):
        value = json.loads(CATALOGUE.read_bytes())
        row = copy.deepcopy(value["entries"][0])
        row["role"] = "semantic_paraphrase_generation"
        value["entries"].append(row)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalogue.json"
            path.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unmapped"):
                public_matrix(path, self.revision)

    def test_scope_evidence_sources_are_exact_committed_reports(self):
        from potbot.evaluation.qualification_scope_catalogue import DEVELOPMENT_EVIDENCE

        root = CATALOGUE.parents[3]
        for path, digest in {
            (v["source_path"], v["source_sha256"]) for v in DEVELOPMENT_EVIDENCE.values()
        }:
            # CI has the complete checkout; a sparse developer checkout can
            # verify the committed blob without writing any archived evidence.
            source = root / path
            raw = (
                source.read_bytes()
                if source.is_file()
                else subprocess.check_output(
                    ["git", "show", "HEAD:" + path],
                    cwd=root,
                )
            )
            self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
        self.assertTrue(all(not v["qualification"] for v in DEVELOPMENT_EVIDENCE.values()))

    def test_precedence_extraction_is_distinct_from_supplied_constraint_ordering(self):
        from potbot.evaluation.qualification_scope_catalogue import DEVELOPMENT_EVIDENCE

        advisory = DEVELOPMENT_EVIDENCE["narrative_order", "standard"]
        self.assertEqual((advisory["correct"], advisory["scored"]), (2, 3))
        raw = (CATALOGUE.parents[3] / advisory["related_extraction_evidence_path"]).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), advisory["related_extraction_evidence_sha256"])
        evidence = json.loads(raw)
        self.assertFalse(evidence["qualification"])
        self.assertFalse(evidence["result"]["gate_met"])
        self.assertEqual((evidence["result"]["correct_cases"], evidence["result"]["matched_terminals"]), (10, 12))
        self.assertEqual(evidence["result"]["native_tokens"], 3937)
        payload = public_matrix(CATALOGUE, self.revision)
        row = next(c for c in payload["cells"] if c["role"] == "narrative_order" and c["difficulty"] == "standard")
        self.assertFalse(row["qualifications"])
        self.assertIn("precedence extraction DEV10/12 failed", render_html(payload))

    def test_objective_ranking_evidence_does_not_confer_qualification(self):
        root = CATALOGUE.parents[3]
        raw = (root / "benchmarks/evidence/2026-12-29-bytefables-glimmer-qwen4b-objective-ranking-dev-negative/index.json").read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), "fe537f5cb668d15a8acc3e878a3dcc83c929f1a11bc005aee468d3b1c8cd3242")
        evidence = json.loads(raw)
        self.assertFalse(evidence["qualification"])
        self.assertTrue(evidence["deterministic_comparator_authoritative"])
        result = evidence["result"]
        self.assertEqual((result["correct_cases"], result["matched_terminals"]), (4, 12))
        self.assertEqual((result["semantic_correct"], result["phonetic_correct"]), (3, 1))
        self.assertFalse(result["human_recall_or_coherence_qualified"])
        self.assertFalse(result["qualification_granted"])

    def test_paired_mutual_selection_is_unqualified_posthoc_diagnostic(self):
        from potbot.evaluation.qualification_scope_catalogue import DEVELOPMENT_EVIDENCE

        advisory = DEVELOPMENT_EVIDENCE["semantic_paraphrase_recognition", "standard"]
        self.assertEqual((advisory["correct"], advisory["scored"]), (9, 12))
        raw = (CATALOGUE.parents[3] / advisory["related_paired_selection_evidence_path"]).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), advisory["related_paired_selection_evidence_sha256"])
        evidence = json.loads(raw)
        self.assertFalse(evidence["qualification"])
        for name in ("finecat_v2_s", "deberta_small"):
            result = evidence[name]["result"]
            self.assertEqual((result["correct_unique"], result["abstained"]), (8, 4))
            self.assertFalse(result["gate_met"])
            self.assertEqual(result["matched_native_directions"], 96)
        diagnostic = evidence["paired_posthoc_diagnostic"]
        self.assertEqual((diagnostic["correct_unique"], diagnostic["both_abstained"]), (10, 2))
        self.assertFalse(diagnostic["prospective_independent_holdout"])
        self.assertFalse(diagnostic["qualification_granted"])
        hold = evidence["finecat_v2_l_fit_zero_dispatch_hold"]
        self.assertEqual(hold["dispatch_count"], 0)
        self.assertFalse(hold["model_loaded"])
        self.assertIsNone(hold["quality_grade"])
        payload = public_matrix(CATALOGUE, self.revision)
        self.assertEqual(payload["qualified_configurations"], len(load_catalogue(CATALOGUE)))
        self.assertFalse(next(c for c in payload["cells"] if c["role"] == "semantic_paraphrase_recognition" and c["difficulty"] == "standard")["qualifications"])

    def test_home_horizons_track_actual_source_constants_without_runtime_import(self):
        from potbot.evaluation.qualification_scope_catalogue import HOME_HORIZONS, HOME_TARGETS

        module = ast.parse(
            CATALOGUE.with_name("home_free_text_bench.py").read_text(encoding="utf-8")
        )
        constants = {
            node.targets[0].id: ast.literal_eval(node.value)
            for node in module.body
            if isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in {"HORIZONS", "TARGETS"}
        }
        self.assertEqual(constants, {"HORIZONS": HOME_HORIZONS, "TARGETS": HOME_TARGETS})

    def test_html_escapes_catalogue_text(self):
        payload = public_matrix(CATALOGUE, self.revision)
        q = next(c["qualifications"][0] for c in payload["cells"] if c["qualifications"])
        q["model"] = '<script>alert("unsafe")</script>'
        q["scope"] = '<img src=x onerror="unsafe">'
        html = render_html(payload)
        self.assertNotIn("<script>alert", html)
        self.assertNotIn("<img src=x", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("&lt;img", html)

    def test_unmapped_role_and_bad_commit_are_rejected(self):
        with self.assertRaises(ValueError):
            public_matrix(CATALOGUE, "main")
        value = json.loads(CATALOGUE.read_bytes())
        row = copy.deepcopy(value["entries"][0])
        row["role"] = "unmapped-specialty"
        value["entries"].append(row)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalogue.json"
            path.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unmapped"):
                public_matrix(path, self.revision)


if __name__ == "__main__":
    unittest.main()
