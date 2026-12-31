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
            self.assertEqual(
                render_html(payload).count("No qualifying configuration recorded"), payload["gaps"]
            )

    def test_new_scopes_are_distinct_never_implicitly_qualified(self):
        payload = public_matrix(CATALOGUE, self.revision)
        rows = {(c["role"], c["difficulty"]): c for c in payload["cells"]}
        new = [c for c in rows.values() if c["role_kind"] == "benchmark_scope"]
        self.assertEqual(len(new), 48)
        selector = rows["bytefables_controlled_rewrite_selection", "standard"]
        feasibility = rows["bytefables_feasibility_preserving_rewrite_selection", "standard"]
        self.assertEqual(
            feasibility["formal_status"], "creator_reviewed_exact_composite_operational"
        )
        self.assertEqual(feasibility["qualifications"][0]["passed"], 110)
        self.assertEqual(feasibility["planned_cases"]["formal_attempts"], 330)
        stateful = rows["bytefables_stateful_controlled_rewrite_selection", "standard"]
        qualified = int(bool(selector["qualifications"])) + 2
        self.assertTrue(all(not c["production_qualified"] for c in new))
        self.assertTrue(
            all(
                not c["qualifications"]
                for c in new
                if c is not selector and c is not feasibility and c is not stateful
            )
        )
        self.assertEqual(payload["new_scope_strict_qualified_cells"], qualified)
        self.assertEqual(payload["new_scope_unqualified_cells"], 30 - qualified)
        self.assertEqual(payload["new_scope_without_advisory_cells"], 1)
        self.assertEqual(selector["planned_cases"]["formal_attempts"], 330)
        stateful = rows["bytefables_stateful_controlled_rewrite_selection", "standard"]
        self.assertEqual(stateful["qualifications"][0]["model"], "qwen3:4b-q5_K_M")
        self.assertEqual(stateful["formal_status"], "creator_reviewed_exact_profile")
        self.assertEqual(stateful["planned_cases"]["development_attempts"], 36)
        self.assertFalse(selector["development_evidence"]["qualification"])
        self.assertEqual(selector["development_evidence"]["correct"], 92)
        self.assertEqual(
            rows["bytefables_controlled_rewrite_selection", "simple"]["status"], "not_applicable"
        )
        self.assertEqual(
            rows["bytefables_controlled_rewrite_selection", "complex"]["status"], "not_applicable"
        )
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
        self.assertEqual(
            hashlib.sha256(raw).hexdigest(), advisory["related_extraction_evidence_sha256"]
        )
        evidence = json.loads(raw)
        self.assertFalse(evidence["qualification"])
        self.assertFalse(evidence["result"]["gate_met"])
        self.assertEqual(
            (evidence["result"]["correct_cases"], evidence["result"]["matched_terminals"]), (10, 12)
        )
        self.assertEqual(evidence["result"]["native_tokens"], 3937)
        payload = public_matrix(CATALOGUE, self.revision)
        row = next(
            c
            for c in payload["cells"]
            if c["role"] == "narrative_order" and c["difficulty"] == "standard"
        )
        self.assertFalse(row["qualifications"])
        self.assertIn("precedence extraction DEV10/12 failed", render_html(payload))

    def test_objective_ranking_evidence_does_not_confer_qualification(self):
        root = CATALOGUE.parents[3]
        raw = (
            root
            / "benchmarks/evidence/2026-12-29-bytefables-glimmer-qwen4b-objective-ranking-dev-negative/index.json"
        ).read_bytes()
        self.assertEqual(
            hashlib.sha256(raw).hexdigest(),
            "fe537f5cb668d15a8acc3e878a3dcc83c929f1a11bc005aee468d3b1c8cd3242",
        )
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
        raw = (
            CATALOGUE.parents[3] / advisory["related_paired_selection_evidence_path"]
        ).read_bytes()
        self.assertEqual(
            hashlib.sha256(raw).hexdigest(), advisory["related_paired_selection_evidence_sha256"]
        )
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
        self.assertFalse(
            next(
                c
                for c in payload["cells"]
                if c["role"] == "semantic_paraphrase_recognition" and c["difficulty"] == "standard"
            )["qualifications"]
        )

    def test_direct_qwen3_formal_recognition_failed_without_qualification(self):
        from potbot.evaluation.qualification_scope_catalogue import DEVELOPMENT_EVIDENCE

        advisory = DEVELOPMENT_EVIDENCE["semantic_paraphrase_recognition", "standard"]
        self.assertEqual((advisory["correct"], advisory["scored"]), (9, 12))
        path = CATALOGUE.parents[3] / advisory["related_formal_recognition_evidence_path"]
        raw = path.read_bytes()
        self.assertEqual(
            hashlib.sha256(raw).hexdigest(), advisory["related_formal_recognition_evidence_sha256"]
        )
        evidence = json.loads(raw)
        grade_raw = (path.parent / evidence["independent_grade_file"]).read_bytes()
        observer_raw = (path.parent / evidence["final_observer_file"]).read_bytes()
        self.assertEqual(
            hashlib.sha256(grade_raw).hexdigest(), evidence["independent_grade_sha256"]
        )
        self.assertEqual(
            hashlib.sha256(grade_raw).hexdigest(),
            "279b248671cb5b5eabdb05b2b88dc486885253469ace73d6e47c976354804266",
        )
        self.assertEqual(
            hashlib.sha256(observer_raw).hexdigest(), evidence["final_observer_sha256"]
        )
        self.assertEqual(
            hashlib.sha256(observer_raw).hexdigest(),
            "398f33bce0e889ee1343f74565e5fd913ce8b74c2cb07af268a33e742d2e790b",
        )
        grade = json.loads(grade_raw)
        observer = json.loads(observer_raw)["statement"]
        result = evidence["result"]
        for key, value in result.items():
            self.assertEqual(value, grade[key])
        self.assertEqual((grade["correct"], grade["material_false_committed"]), (103, 7))
        self.assertEqual(
            (grade["matched_native_attempts"], grade["invalid_or_unmatched"]), (110, 0)
        )
        self.assertAlmostEqual(grade["wilson_lower_95"], 0.874442538117898)
        self.assertLess(grade["correct"], grade["gate"]["minimum_correct"])
        self.assertGreater(
            grade["material_false_committed"], grade["gate"]["maximum_material_false"]
        )
        self.assertLess(grade["wilson_lower_95"], grade["gate"]["minimum_wilson_lower_95"])
        self.assertTrue(grade["gate"]["forced_choice_requires_110_correct"])
        self.assertFalse(grade["passed"])
        categories = grade["per_material_category"]
        self.assertEqual(
            {
                name: row["material_false"]
                for name, row in categories.items()
                if row["material_false"]
            },
            {"comparative": 2, "conditional-unknown": 2, "modality": 1, "temporal": 2},
        )
        self.assertEqual(sum(row["correct"] for row in categories.values()), 103)
        self.assertEqual(sum(row["total"] for row in categories.values()), 110)
        self.assertEqual(evidence["profile_sha256"], grade["model_configuration_profile_sha256"])
        self.assertEqual(
            observer["verification_scope"], "artifact_verification_only_no_independent_live_pid"
        )
        self.assertEqual(observer["aggregate_archive_sha256"], grade["aggregate_archive_sha256"])
        self.assertEqual(
            observer["final_checkpoint_journal_sha256"], grade["checkpoint_journal_sha256"]
        )
        self.assertEqual(len(observer["group_records"]), 37)
        history = observer["continuation_history"]
        self.assertEqual(history, evidence["completion"]["continuation_history"])
        self.assertEqual([entry["prefix_attempts"] for entry in history], [12, 36, 45])
        self.assertEqual([entry["start_group"] for entry in history], [4, 12, 15])
        self.assertEqual(evidence["completion"]["matched_native_attempts"], 110)
        self.assertTrue(evidence["completion"]["no_replay_or_repair"])
        self.assertFalse(evidence["qualification"])
        self.assertFalse(evidence["qualification_granted"])
        self.assertFalse(evidence["model_or_live_admission_grant"])
        payload = public_matrix(CATALOGUE, self.revision)
        self.assertEqual(payload["qualified_configurations"], len(load_catalogue(CATALOGUE)))
        cell = next(
            c
            for c in payload["cells"]
            if c["role"] == "semantic_paraphrase_recognition" and c["difficulty"] == "standard"
        )
        self.assertFalse(cell["qualifications"])
        self.assertIn("distinct R2 formal 103/110", render_html(payload))

    def test_finecat_v2l_standard_paired_dev_is_negative_and_posthoc_only(self):
        from potbot.evaluation.qualification_scope_catalogue import DEVELOPMENT_EVIDENCE

        advisory = DEVELOPMENT_EVIDENCE["semantic_paraphrase_recognition", "standard"]
        self.assertEqual((advisory["correct"], advisory["scored"]), (9, 12))
        path = CATALOGUE.parents[3] / advisory["related_finecat_v2l_standard_evidence_path"]
        raw = path.read_bytes()
        self.assertEqual(
            hashlib.sha256(raw).hexdigest(),
            advisory["related_finecat_v2l_standard_evidence_sha256"],
        )
        evidence = json.loads(raw)
        grade_raw = (path.parent / evidence["independent_grade_file"]).read_bytes()
        self.assertEqual(
            hashlib.sha256(grade_raw).hexdigest(), evidence["independent_grade_sha256"]
        )
        self.assertEqual(
            hashlib.sha256(grade_raw).hexdigest(),
            "a38995a4b818bc522b76d3cd631873847e89e4931b350cdeab31f6680172a5aa",
        )
        grade = json.loads(grade_raw)
        result = evidence["result"]
        for key, value in result.items():
            self.assertEqual(value, grade[key])
        self.assertEqual(
            (grade["matched_native_directions"], grade["correct_unique"], grade["abstained"]),
            (96, 9, 3),
        )
        self.assertEqual((grade["abstain_multiple_mutual"], grade["abstain_no_mutual"]), (2, 1))
        self.assertEqual(
            (
                grade["false_committed_unique_preferences"],
                grade["material_distractors_mutually_supported"],
            ),
            (0, 2),
        )
        self.assertFalse(grade["gate_met"])
        self.assertFalse(grade["qualification_granted"])
        self.assertFalse(evidence["qualification"])
        self.assertFalse(evidence["qualification_granted"])
        self.assertFalse(evidence["model_or_live_admission_grant"])
        self.assertEqual(evidence["profile_sha256"], grade["profile_sha256"])
        config = evidence["exact_model_configuration"]
        self.assertEqual(
            (config["cold_memory_kib"], config["resident_memory_kib"]), (8388608, 4194304)
        )
        self.assertEqual(
            config["rule"], "both-direction-unique-entailment-argmax-probability-ge-0.70"
        )
        self.assertTrue(evidence["prior_fit_profile"]["separate_zero_dispatch_admission_hold"])
        self.assertTrue(evidence["prior_fit_profile"]["not_executed_in_this_run"])
        artifacts = evidence["native_evidence"]
        for name, key in (
            ("proof", "proof_sha256"),
            ("completion", "seal_sha256"),
            ("cleanup", "cleanup_sha256"),
        ):
            artifact = artifacts[name]
            actual = (path.parent / artifact["file"]).read_bytes()
            self.assertEqual(hashlib.sha256(actual).hexdigest(), artifact["sha256"])
            self.assertEqual(artifact["sha256"], grade[key])
        complete = json.loads((path.parent / artifacts["completion"]["file"]).read_bytes())
        cleanup = json.loads((path.parent / artifacts["cleanup"]["file"]).read_bytes())
        self.assertEqual((complete["directions"], complete["groups"]), (96, 12))
        self.assertIsNone(complete["grade"])
        self.assertTrue(cleanup["lane_lock_free"])
        self.assertTrue(cleanup["visible_native_owner_absent"])
        self.assertTrue(cleanup["v2l_fit_run_absent"])
        diagnostics = evidence["paired_posthoc_diagnostics"]
        self.assertEqual(diagnostics, grade["paired_posthoc_diagnostic"])
        for name in ("FineCat_v2S", "DeBERTa_small"):
            counts = diagnostics[name]["paired_counts"]
            self.assertEqual(
                (counts["posthoc_union_unique_correct"], counts["both_abstain"]), (11, 1)
            )
            self.assertEqual(
                (
                    counts["both_same_unique"],
                    counts["first_only_unique"],
                    counts["second_only_unique"],
                ),
                (6, 3, 2),
            )
            self.assertEqual(
                (counts["posthoc_union_unique_false"], counts["conflicting_unique"]), (0, 0)
            )
        self.assertTrue(evidence["paired_posthoc_constraints"]["not_prospective"])
        self.assertFalse(evidence["paired_posthoc_constraints"]["thresholds_tuned"])
        self.assertFalse(evidence["paired_posthoc_constraints"]["qualification_granted"])
        payload = public_matrix(CATALOGUE, self.revision)
        self.assertEqual(payload["qualified_configurations"], len(load_catalogue(CATALOGUE)))
        cell = next(
            c
            for c in payload["cells"]
            if c["role"] == "semantic_paraphrase_recognition" and c["difficulty"] == "standard"
        )
        self.assertFalse(cell["qualifications"])
        self.assertIn("FineCat v2-L original standard paired R3 DEV9/12", render_html(payload))

    def test_finecat_v2xl_formal_negative_exact_archive_and_scoped_signature(self):
        from cryptography.hazmat.primitives.serialization import load_pem_public_key

        from potbot.evaluation.qualification_scope_catalogue import DEVELOPMENT_EVIDENCE

        def digest(raw):
            return hashlib.sha256(raw).hexdigest()

        advisory = DEVELOPMENT_EVIDENCE["semantic_paraphrase_recognition", "standard"]
        self.assertEqual((advisory["correct"], advisory["scored"]), (9, 12))
        path = CATALOGUE.parents[3] / advisory["related_finecat_v2xl_formal_evidence_path"]
        raw = path.read_bytes()
        self.assertEqual(digest(raw), advisory["related_finecat_v2xl_formal_evidence_sha256"])
        evidence = json.loads(raw)
        self.assertFalse(evidence["qualification"])
        self.assertFalse(evidence["qualification_granted"])
        self.assertFalse(evidence["model_or_live_admission_grant"])
        archive = evidence["actual_archive"]
        self.assertEqual(archive["bytes"], 638501)
        self.assertEqual(
            archive["sha256"], "f3bacce87a8ff81ee43bdac5ca5c7f9b1d97765e97b0e73d5a8384bce55b547b"
        )
        self.assertFalse(archive["committed_in_repository"])
        for key in ("manifest", "independent_grade", "observer", "predispatch_plan"):
            self.assertEqual(
                digest((path.parent / evidence[key]["file"]).read_bytes()), evidence[key]["sha256"]
            )
        manifest = json.loads((path.parent / evidence["manifest"]["file"]).read_bytes())
        self.assertEqual(
            evidence["manifest"]["sha256"],
            "9d933647b2b175c811942eeeb30aff85fcf1a4735b80295003128672451da15b",
        )
        self.assertEqual(len(manifest["all_files"]), 10)
        self.assertEqual(sum(m["path"].startswith("native/") for m in manifest["all_files"]), 6)
        members = {m["path"]: m["sha256"] for m in manifest["all_files"]}
        self.assertEqual(
            members["grade/independent-grade.json"], evidence["independent_grade"]["sha256"]
        )
        self.assertEqual(
            members["observer/observer-final-negative.json"], evidence["observer"]["sha256"]
        )
        self.assertEqual(
            members["campaign/campaign.jsonl"], evidence["provenance"]["campaign_sha256"]
        )
        self.assertTrue(manifest["no_reference_or_private_key_contents"])
        grade = json.loads((path.parent / evidence["independent_grade"]["file"]).read_bytes())
        for key, value in evidence["result"].items():
            self.assertEqual(grade[key], value)
        self.assertEqual(
            (grade["matched"], grade["groups_sealed"], grade["families"]), (880, 11, 110)
        )
        self.assertEqual((grade["correct"], grade["wrong"], grade["abstained"]), (58, 0, 52))
        self.assertEqual(
            (
                grade["no_mutual_choice"],
                grade["ambiguous"],
                grade["false_mutual_distractors"],
                grade["gold_mutual"],
            ),
            (39, 13, 14, 71),
        )
        self.assertAlmostEqual(grade["wilson95_lower"], 0.4346369434623868)
        self.assertFalse(grade["gate_pass"])
        self.assertEqual(evidence["independent_grade"]["sha256"], manifest["grade_sha256"])
        envelope = json.loads((path.parent / evidence["observer"]["file"]).read_bytes())
        self.assertEqual(evidence["observer"]["sha256"], manifest["final_observer_envelope_sha256"])
        self.assertEqual(
            evidence["observer"]["sha256"],
            "eb4c556dad1e3213a7ac94f01ecdc0be58c1c7916cf4baf96dc7fd2991e7937c",
        )
        statement = envelope["payload"]
        for key in (
            "correct",
            "wrong",
            "abstained",
            "false_mutual_distractors",
            "matched",
            "groups_sealed",
            "gate_pass",
            "wilson95_lower",
        ):
            self.assertEqual(statement[key], grade[key])
        self.assertEqual(statement["grade_sha256"], manifest["grade_sha256"])
        self.assertEqual(
            statement["qualification_state"], "failed_negative_benchmark_evidence_only"
        )
        self.assertEqual(
            statement["scope_limit"], "artifact readback only; no independent live PID witness"
        )
        self.assertTrue(statement["postrun_owner_and_campaign_locks_free"])
        self.assertTrue(statement["postrun_model_and_runtime_exact"])
        statement_bytes = (
            json.dumps(statement, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
        ).encode()
        self.assertEqual(digest(statement_bytes), manifest["final_signed_payload_sha256"])
        public_key = (path.parent / evidence["observer"]["public_key_file"]).read_bytes()
        self.assertEqual(digest(public_key), evidence["observer"]["public_key_sha256"])
        load_pem_public_key(public_key).verify(
            bytes.fromhex(envelope["signature_hex"]), statement_bytes
        )
        plan_raw = (path.parent / evidence["predispatch_plan"]["file"]).read_bytes()
        self.assertEqual(digest(plan_raw), evidence["provenance"]["plan_sha256"])
        plan = json.loads(plan_raw)
        self.assertEqual(
            (plan["cold_KiB"], plan["resident_KiB"], plan["threshold"]), (9000000, 4194304, 0.70)
        )
        self.assertEqual(
            (plan["cases"], plan["required_directions"], plan["groups"]), (110, 880, 11)
        )
        self.assertFalse(evidence["provenance"]["sealed_reference_contents_included"])
        self.assertFalse(evidence["provenance"]["private_key_contents_included"])
        payload = public_matrix(CATALOGUE, self.revision)
        self.assertEqual(payload["qualified_configurations"], len(load_catalogue(CATALOGUE)))
        cell = next(
            c
            for c in payload["cells"]
            if c["role"] == "semantic_paraphrase_recognition" and c["difficulty"] == "standard"
        )
        self.assertFalse(cell["qualifications"])
        self.assertIn("distinct R1 formal 58/110", render_html(payload))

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
