import copy
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from potbot.evaluation.offline_model_qualifications import (
    SCHEMA,
    coverage,
    load_catalogue,
    validate_catalogue,
)


class OfflineQualificationsTests(unittest.TestCase):
    def setUp(self):
        self.records = load_catalogue()

    def test_bundled_scoped_records_without_installation(self):
        # The accepted catalogue is append-only; later independent qualifications
        # must not erase or alter any of these already-reviewed results.
        self.assertGreaterEqual(len(self.records), 113)
        self.assertEqual(
            [(r["role"], r["difficulty"], r["passed"]) for r in self.records[:113]],
            [
                ("reasoning", "simple", 563),
                ("coding", "simple", 562),
                ("evaluation", "simple", 563),
                ("evaluation", "complex", 53),
                ("evaluation", "simple", 563),
                ("evaluation", "simple", 562),
                ("planning", "standard", 109),
                ("planning", "complex", 53),
                ("extraction", "complex", 52),
                ("extraction", "simple", 563),
                ("extraction", "standard", 110),
                ("research", "complex", 53),
                ("evaluation", "complex", 52),
                ("research", "simple", 563),
                ("evaluation", "standard", 109),
                ("planning", "simple", 563),
                ("planning", "standard", 110),
                ("steering", "simple", 563),
                ("steering", "standard", 110),
                ("steering", "complex", 53),
                ("evaluation", "simple", 562),
                ("reasoning", "standard", 109),
                ("reasoning", "standard", 110),
                ("research", "standard", 109),
                ("coding", "standard", 110),
                ("coding", "complex", 53),
                ("reasoning", "complex", 52),
                ("adjudication", "complex", 53),
                ("tool_selection", "standard", 110),
                ("tool_selection", "standard", 109),
                ("tool_selection", "complex", 52),
                ("classification", "complex", 52),
                ("classification", "standard", 109),
                ("adjudication", "standard", 109),
                ("adjudication", "simple", 563),
                ("tool_selection", "simple", 562),
                ("synthesis", "simple", 563),
                ("synthesis", "complex", 53),
                ("synthesis", "standard", 110),
                ("ocr_text", "simple", 563),
                ("ocr_text", "standard", 110),
                ("ocr_text", "complex", 53),
                ("ocr_spatial", "standard", 110),
                ("ocr_text", "simple", 563),
                ("ocr_text", "standard", 110),
                ("ocr_text", "complex", 53),
                ("ocr_spatial", "simple", 563),
                ("ocr_spatial", "standard", 110),
                ("ocr_spatial", "complex", 53),
                ("failure_recovery", "complex", 52),
                ("tool_invocation", "complex", 52),
                ("failure_recovery", "standard", 109),
                ("evidence_verification", "standard", 109),
                ("context_memory_management", "standard", 110),
                ("code_review", "standard", 110),
                ("training_data_curation", "standard", 109),
                ("steering", "standard", 110),
                ("tool_invocation", "standard", 110),
                ("browser_gui_operation", "complex", 53),
                ("browser_gui_operation", "complex", 52),
                ("code_review", "simple", 563),
                ("evidence_verification", "standard", 109),
                ("audio_understanding", "simple", 563),
                ("training_data_curation", "complex", 52),
                ("document_understanding", "simple", 563),
                ("workflow_decomposition", "simple", 563),
                ("workflow_decomposition", "standard", 110),
                ("workflow_decomposition", "complex", 53),
                ("evidence_verification", "simple", 563),
                ("evidence_verification", "complex", 53),
                ("failure_recovery", "simple", 563),
                ("tool_invocation", "simple", 563),
                ("document_understanding", "standard", 110),
                ("document_understanding", "complex", 53),
                ("audio_understanding", "standard", 110),
                ("audio_understanding", "complex", 53),
                ("code_review", "complex", 53),
                ("training_data_curation", "simple", 563),
                ("vision_grounded_action", "simple", 563),
                ("vision_grounded_action", "standard", 110),
                ("vision_grounded_action", "complex", 53),
                ("free_text_synthesis", "simple", 563),
                ("free_text_synthesis", "standard", 110),
                ("free_text_synthesis", "complex", 53),
                ("context_memory_management", "complex", 53),
                ("context_memory_management", "simple", 563),
                ("object_detection", "simple", 563),
                ("object_detection", "standard", 110),
                ("object_detection", "complex", 53),
                ("semantic_vision", "simple", 563),
                ("semantic_vision", "standard", 110),
                ("semantic_vision", "complex", 53),
                ("reasoning", "simple", 562),
                ("reasoning", "simple", 563),
                ("evaluation", "simple", 563),
                ("synthesis", "simple", 563),
                ("synthesis", "standard", 110),
                ("synthesis", "complex", 53),
                ("synthesis", "complex", 53),
                ("debugging", "simple", 563),
                ("synthesis", "complex", 53),
                ("debugging", "standard", 110),
                ("debugging", "complex", 53),
                ("code_patch_generation", "simple", 563),
                ("code_patch_generation", "standard", 110),
                ("synthesis", "standard", 109),
                ("code_patch_generation", "complex", 53),
                ("layout_understanding", "simple", 563),
                ("layout_understanding", "standard", 110),
                ("layout_understanding", "complex", 53),
                ("browser_gui_operation", "simple", 563),
                ("browser_gui_operation", "standard", 110),
                ("classification", "simple", 563),
            ],
        )
        self.assertTrue(all("installation_status" not in r for r in self.records))
        self.assertTrue(all(r["qualification_status"] == "offline_qualified" for r in self.records))

    def test_qwen_profiles_are_distinct_scoped_receipts(self):
        qwen = [
            r
            for r in self.records
            if r["model"] == "qwen3.5:4b-q4_K_M" and r["role"] == "evaluation"
        ]
        self.assertEqual(len(qwen), 2)
        self.assertEqual({r["specialization"] for r in qwen}, {"evaluation:routing"})
        self.assertEqual(
            {r["runtime"]["io_profile"]: r["passed"] for r in qwen},
            {"raw-v1": 563, "qwen35-native-chat-v1": 562},
        )
        self.assertEqual(len({r["artifact"]["sha256"] for r in qwen}), 1)
        self.assertEqual(len({r["evidence_sha256"] for r in qwen}), 2)
        self.assertTrue(all(r["qualification_status"] == "offline_qualified" for r in qwen))
        cell = next(
            c
            for c in coverage(self.records)["cells"]
            if c["role"] == "evaluation" and c["difficulty"] == "simple"
        )
        self.assertGreaterEqual(len(cell["qualifications"]), 5)
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_qwen_planning_qualifies_only_scoped_medium_and_complex(self):
        planning = [
            r for r in self.records if r["role"] == "planning" and r["model"] == "qwen3.5:4b-q4_K_M"
        ]
        self.assertEqual(len(planning), 2)
        self.assertEqual({r["specialization"] for r in planning}, {"planning:routing"})
        self.assertEqual(
            {r["difficulty"]: (r["passed"], r["case_count"]) for r in planning},
            {"standard": (109, 110), "complex": (53, 53)},
        )
        self.assertTrue(
            all(r["runtime"]["io_profile"] == "qwen35-native-chat-v1" for r in planning)
        )
        cells = {
            c["difficulty"]: c for c in coverage(self.records)["cells"] if c["role"] == "planning"
        }
        for difficulty in ("simple", "standard", "complex"):
            self.assertEqual(cells[difficulty]["status"], "scoped_offline_qualification")
            self.assertEqual(cells[difficulty]["live_admission"], "separate_required")

    def test_extraction_receipt_is_scoped_to_verified_record(self):
        rows = [r for r in self.records if r["role"] == "extraction"]
        self.assertEqual(len(rows), 3)
        self.assertEqual({r["specialization"] for r in rows}, {"extraction:verified_record_v2"})
        self.assertEqual({r["runtime"]["io_profile"] for r in rows}, {"semantic-record-v1"})
        self.assertEqual(
            {r["difficulty"]: (r["case_count"], r["passed"]) for r in rows},
            {"simple": (563, 563), "standard": (110, 110), "complex": (53, 52)},
        )
        pins = {r["difficulty"]: r["runtime"]["execution_pin"] for r in rows}
        self.assertEqual(pins["simple"], pins["standard"])
        self.assertNotEqual(pins["simple"], pins["complex"])
        self.assertTrue(all(r["wilson_lower_95"] >= r["target"] for r in rows))

    def test_nemotron_reasoning_receipts_are_scoped(self):
        rows = [
            r
            for r in self.records
            if r["model"] == "nemotron-3-nano:4b-q4_K_M"
            and r["runtime"].get("io_profile") == "nemotron-native-chat-v1"
        ]
        self.assertEqual(len(rows), 12)
        self.assertEqual(
            {r["specialization"] for r in rows},
            {
                "research:routing",
                "evaluation:routing",
                "planning:routing",
                "steering:routing",
                "reasoning:routing",
            },
        )
        self.assertEqual(
            {(r["role"], r["difficulty"]): r["passed"] for r in rows},
            {
                ("research", "complex"): 53,
                ("evaluation", "complex"): 52,
                ("research", "simple"): 563,
                ("evaluation", "standard"): 109,
                ("planning", "simple"): 563,
                ("planning", "standard"): 110,
                ("steering", "simple"): 563,
                ("steering", "standard"): 110,
                ("steering", "complex"): 53,
                ("evaluation", "simple"): 562,
                ("reasoning", "standard"): 109,
                ("reasoning", "simple"): 562,
            },
        )
        self.assertEqual({r["runtime"]["io_profile"] for r in rows}, {"nemotron-native-chat-v1"})
        self.assertEqual(len({r["runtime"]["execution_pin"] for r in rows}), 1)

    def test_cli_does_not_contact_runner(self):
        completed = subprocess.run(
            [sys.executable, "-m", "potbot", "offline-qualifications"],
            capture_output=True,
            check=True,
            text=True,
            timeout=10,
        )
        result = json.loads(completed.stdout)
        self.assertEqual(result["deployment_availability"], "not_checked")
        self.assertEqual(result["live_admission"], "separate_required")
        self.assertEqual(result["entries"], self.records)

    def test_cannot_relabel_failed_or_incomplete_horizon(self):
        for field, value in (
            ("passed", 561),
            ("case_count", 562),
            ("passed", True),
            ("target", 0.9),
            ("wilson_lower_95", 1.0),
            ("qualification_status", "live_qualified"),
        ):
            with self.subTest(field=field, value=value):
                row = copy.deepcopy(self.records[0])
                row[field] = value
                with self.assertRaises(ValueError):
                    validate_catalogue({"schema": SCHEMA, "entries": [row]})

    def test_missing_evidence_pin_and_duplicate(self):
        for key in ("artifact", "suite_sha256", "evidence_sha256", "source_sha256"):
            row = copy.deepcopy(self.records[0])
            row.pop(key)
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_catalogue({"schema": SCHEMA, "entries": [row]})
        with self.assertRaises(ValueError):
            validate_catalogue({"schema": SCHEMA, "entries": [self.records[0]] * 2})

    def test_duplicate_json_field_rejected(self):
        with TemporaryDirectory() as d:
            path = Path(d) / "duplicate.json"
            path.write_text('{"schema":"a","schema":"b","entries":[]}')
            with self.assertRaises(ValueError):
                load_catalogue(path)

    def test_live_route_authority_cannot_be_injected(self):
        row = copy.deepcopy(self.records[0])
        row["live_route_eligible"] = True
        with self.assertRaises(ValueError):
            validate_catalogue({"schema": SCHEMA, "entries": [row]})

    def test_coverage_reports_every_gap_and_narrow_scope(self):
        matrix = coverage(self.records)
        self.assertEqual(matrix["cell_count"], 33)
        self.assertEqual(matrix["cells_with_scoped_qualification"], 33)
        missing = {(c["role"], c["difficulty"]) for c in matrix["cells"] if c["status"] == "gap"}
        self.assertFalse(missing)
        self.assertEqual(matrix["gaps"], len(missing))
        self.assertEqual(
            matrix["gaps_by_difficulty"], {"simple": len(missing), "standard": 0, "complex": 0}
        )
        cell = next(
            c for c in matrix["cells"] if c["role"] == "evaluation" and c["difficulty"] == "complex"
        )
        self.assertEqual(cell["status"], "scoped_offline_qualification")
        self.assertEqual(
            cell["qualifications"][0]["specialization"], "binary document/claim factual support"
        )
        self.assertEqual(cell["live_admission"], "separate_required")
        self.assertEqual(coverage([])["gaps"], 33)

    def test_multiple_candidates_do_not_inflate_covered_cells(self):
        second = copy.deepcopy(self.records[0])
        second["model"] = "another-pinned-model"
        before = coverage(self.records)
        matrix = coverage([*self.records, second])
        self.assertEqual(
            matrix["cells_with_scoped_qualification"], before["cells_with_scoped_qualification"]
        )
        self.assertEqual(matrix["gaps"], before["gaps"])

        def reasoning_simple(result):
            return next(
                c
                for c in result["cells"]
                if c["role"] == "reasoning" and c["difficulty"] == "simple"
            )

        prior = reasoning_simple(before)
        cell = reasoning_simple(matrix)
        self.assertEqual(len(cell["qualifications"]), len(prior["qualifications"]) + 1)
        self.assertEqual(cell["qualifications"][:-1], prior["qualifications"])
        self.assertEqual(cell["qualifications"][-1]["model"], "another-pinned-model")

    def test_extended_qwen_reasoning_exact_budget_and_distinct_candidate(self):
        rows = [
            r
            for r in self.records
            if r["model"] == "qwen3.5:4b-q4_K_M"
            and r["role"] == "reasoning"
            and r["difficulty"] == "standard"
        ]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["passed"], row["case_count"]), (110, 110))
        self.assertEqual(row["runtime"]["target"]["max_output_tokens"], 4096)
        self.assertEqual(row["runtime"]["io_profile"], "qwen35-native-chat-v1")
        self.assertEqual(
            row["runtime"]["execution_pin"],
            "fbfedb483130336b1392c5cbeccc8a1515421718ff88eb2edefd0d217a0af15d",
        )
        cell = next(
            c
            for c in coverage(self.records)["cells"]
            if c["role"] == "reasoning" and c["difficulty"] == "standard"
        )
        self.assertEqual(len(cell["qualifications"]), 2)
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_nemotron_research_metadata_ranking_is_narrow(self):
        rows = [
            r for r in self.records if r["specialization"] == "research:research-eligibility-v2"
        ]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(
            (row["role"], row["difficulty"], row["passed"], row["case_count"]),
            ("research", "standard", 109, 110),
        )
        self.assertEqual(row["runtime"]["io_profile"], "research-eligibility-v2")
        cell = next(
            c
            for c in coverage(self.records)["cells"]
            if c["role"] == "research" and c["difficulty"] == "standard"
        )
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_nemotron_coding_fix_choice_does_not_grant_execution(self):
        rows = [r for r in self.records if r["specialization"] == "coding:coding-fix-selection-v1"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(
            (row["role"], row["difficulty"], row["passed"], row["case_count"]),
            ("coding", "standard", 110, 110),
        )
        self.assertEqual(row["runtime"]["io_profile"], "coding-fix-selection-v1")
        cell = next(
            c
            for c in coverage(self.records)["cells"]
            if c["role"] == "coding" and c["difficulty"] == "standard"
        )
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_gemma_hard_fix_selection_is_narrow_and_requires_live_admission(self):
        rows = [
            r for r in self.records if r["specialization"] == "coding:coding-fix-selection-hard-v1"
        ]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(
            (row["model"], row["role"], row["difficulty"], row["passed"], row["case_count"]),
            ("gemma4:e4b-text-offload", "coding", "complex", 53, 53),
        )
        self.assertEqual(row["runtime"]["io_profile"], "coding-fix-selection-v1")
        self.assertEqual(row["runtime"]["fixture"], "coding-fix-selection-hard-v1")
        cell = next(
            c
            for c in coverage(self.records)["cells"]
            if c["role"] == "coding" and c["difficulty"] == "complex"
        )
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_gemma_difficult_reasoning_requires_exact_adapter(self):
        rows = [
            r
            for r in self.records
            if r["model"] == "gemma4:e4b-text-offload"
            and r["role"] == "reasoning"
            and r["difficulty"] == "complex"
        ]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(
            (row["model"], row["passed"], row["case_count"]), ("gemma4:e4b-text-offload", 52, 53)
        )
        self.assertEqual(row["specialization"], "reasoning:routing")
        self.assertEqual(row["runtime"]["io_profile"], "gemma4-native-chat-v1")
        self.assertEqual(row["runtime"]["fixture"], "routing")
        self.assertTrue(any("40/53" in text for text in row["limitations"]))
        cell = next(
            c
            for c in coverage(self.records)["cells"]
            if c["role"] == "reasoning" and c["difficulty"] == "complex"
        )
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_gemma_difficult_adjudication_preserves_width_and_adapter(self):
        rows = [
            r for r in self.records if r["role"] == "adjudication" and r["difficulty"] == "complex"
        ]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(
            (row["model"], row["difficulty"], row["passed"], row["case_count"]),
            ("gemma4:e4b-text-offload", "complex", 53, 53),
        )
        self.assertEqual(row["specialization"], "adjudication:2-way:json_packet")
        self.assertEqual(row["runtime"]["width"], 2)
        self.assertEqual(row["runtime"]["join_profile"], "json_packet")
        self.assertEqual(row["runtime"]["io_profile"], "gemma4-native-chat-v1")
        self.assertTrue(any("10/53" in text for text in row["limitations"]))
        cell = next(
            c
            for c in coverage(self.records)["cells"]
            if c["role"] == "adjudication" and c["difficulty"] == "complex"
        )
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_medium_tool_selection_receipt_scopes_projection(self):
        rows = [
            r
            for r in self.records
            if r["role"] == "tool_selection" and r["difficulty"] == "standard"
        ]
        self.assertEqual(len(rows), 2)
        row = next(r for r in rows if r["model"] == "nemotron-3-nano:4b-q4_K_M")
        self.assertEqual(
            (row["difficulty"], row["passed"], row["case_count"]), ("standard", 110, 110)
        )
        self.assertEqual(row["specialization"], "tool_selection:read-only-tool-conjunction-v1")
        self.assertEqual(row["runtime"]["io_profile"], "read-only-tool-projection-v1")
        self.assertTrue(any("44/44 abstentions" in text for text in row["limitations"]))
        cell = next(
            c
            for c in coverage(self.records)["cells"]
            if c["role"] == "tool_selection" and c["difficulty"] == "standard"
        )
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_qwen_medium_tool_selection_alternative(self):
        row = next(
            r
            for r in self.records
            if r["model"] == "qwen3.5:4b-q4_K_M"
            and r["role"] == "tool_selection"
            and r["difficulty"] == "standard"
        )
        self.assertEqual(
            (row["difficulty"], row["passed"], row["case_count"]), ("standard", 109, 110)
        )
        self.assertEqual(row["runtime"]["io_profile"], "read-only-tool-projection-v1")
        self.assertTrue(any("43/44 abstentions" in text for text in row["limitations"]))

    def test_qwen_complex_tool_selection_scope(self):
        row = next(
            r
            for r in self.records
            if r["specialization"] == "tool_selection:read-only-tool-multiconstraint-v1"
        )
        self.assertEqual((row["difficulty"], row["passed"], row["case_count"]), ("complex", 52, 53))
        self.assertEqual(row["runtime"]["io_profile"], "read-only-tool-projection-v1")
        cell = next(
            c
            for c in coverage(self.records)["cells"]
            if c["role"] == "tool_selection" and c["difficulty"] == "complex"
        )
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_nemotron_complex_classification_scoped_taxonomy(self):
        row = next(
            r
            for r in self.records
            if r["specialization"] == "classification:contrastive-immediate-intent-v1"
        )
        self.assertEqual((row["difficulty"], row["passed"], row["case_count"]), ("complex", 52, 53))
        self.assertEqual(row["runtime"]["io_profile"], "contrastive-immediate-intent-v1")
        cell = next(
            c
            for c in coverage(self.records)["cells"]
            if c["role"] == "classification" and c["difficulty"] == "complex"
        )
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_trained_role_specialist_is_scoped_checkpoint(self):
        row = next(r for r in self.records if r["model"] == "potbot-linear-role-specialist-v5")
        self.assertEqual(
            (row["role"], row["difficulty"], row["passed"], row["case_count"]),
            ("classification", "standard", 109, 110),
        )
        self.assertEqual(row["artifact"]["kind"], "checkpoint")
        cell = next(
            c
            for c in coverage(self.records)["cells"]
            if c["role"] == "classification" and c["difficulty"] == "standard"
        )
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_gemma_medium_keyed_adjudication_scope(self):
        row = next(
            r
            for r in self.records
            if r["specialization"] == "adjudication:2-way:keyed-choice-json-packet-v1"
            and r["difficulty"] == "standard"
        )
        self.assertEqual(
            (row["difficulty"], row["passed"], row["case_count"]), ("standard", 109, 110)
        )
        self.assertEqual(row["runtime"]["width"], 2)
        self.assertEqual(row["runtime"]["join_profile"], "keyed-choice-json-packet-v1")
        self.assertEqual(row["runtime"]["io_profile"], "keyed-choice-json-packet-v1")
        cell = next(
            c
            for c in coverage(self.records)["cells"]
            if c["role"] == "adjudication" and c["difficulty"] == "standard"
        )
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_nemotron_simple_keyed_adjudication_scope(self):
        row = next(
            r for r in self.records if r["role"] == "adjudication" and r["difficulty"] == "simple"
        )
        self.assertEqual((row["passed"], row["case_count"]), (563, 563))
        self.assertEqual(row["runtime"]["width"], 2)
        self.assertEqual(row["runtime"]["join_profile"], "keyed-choice-json-packet-v1")
        cell = next(
            c
            for c in coverage(self.records)["cells"]
            if c["role"] == "adjudication" and c["difficulty"] == "simple"
        )
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_typed_simple_tool_selection_is_exact_scoped_evidence(self):
        row = next(
            r for r in self.records if r["role"] == "tool_selection" and r["difficulty"] == "simple"
        )
        self.assertEqual((row["passed"], row["case_count"]), (562, 563))
        self.assertEqual(
            row["runtime"]["io_profile"], "typed-domain-vocabulary-exact-tool-resolution-v3"
        )
        cell = next(
            c
            for c in coverage(self.records)["cells"]
            if c["role"] == "tool_selection" and c["difficulty"] == "simple"
        )
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_distilbert_simple_direct_intent_is_exact_scoped_checkpoint(self):
        rows = [
            r
            for r in self.records
            if r["model"] == "potbot-distilbert-direct-intent-specialist-v2"
            and r["role"] == "classification"
            and r["difficulty"] == "simple"
        ]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["passed"], row["case_count"]), (563, 563))
        self.assertEqual(row["artifact"]["kind"], "checkpoint")
        self.assertEqual(
            row["artifact"]["sha256"],
            "171eb5e4091ff0e73709894644e2434980315665b6a3dd8bda2f3c41fc5e1d31",
        )
        self.assertGreaterEqual(row["wilson_lower_95"], 0.99)
        self.assertEqual(row["runtime"]["target"]["roles"], ["classification"])
        self.assertEqual(len(row["runtime"]["target"]["parameters"]["role_order"]), 10)
        self.assertEqual(row["runtime"]["prior_accepted_exact_normalized_overlaps"], 0)
        self.assertFalse(row["runtime"]["live_admission"])
        cell = next(
            c
            for c in coverage(self.records)["cells"]
            if c["role"] == "classification" and c["difficulty"] == "simple"
        )
        self.assertEqual(cell["status"], "scoped_offline_qualification")
        self.assertEqual(cell["deployment_availability"], "not_checked")
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_expanded_coverage_is_audit_only_and_counts_vision_cells_once(self):
        matrix = coverage(self.records, expanded=True)
        selector = matrix["new_scope_strict_qualified_cells"]
        self.assertIn(selector, (2, 3))
        self.assertEqual(matrix["cell_count"], 138)
        self.assertEqual(matrix["eligible_cell_count"], 120)
        self.assertEqual(matrix["excluded_cell_count"], 18)
        self.assertEqual(matrix["legacy_expanded_coverage"], {"covered": 90, "total": 90})
        self.assertEqual(matrix["cells_with_scoped_qualification"], 90 + selector)
        missing = {
            (c["role"], c["difficulty"])
            for c in matrix["cells"]
            if c.get("eligible", True) and c["status"] != "scoped_offline_qualification"
        }
        self.assertEqual(matrix["gaps"], 30 - selector)
        self.assertEqual(matrix["gaps"], len(missing))
        self.assertEqual(matrix["cells_with_scoped_qualification"] + matrix["gaps"], 120)
        # Every actual row must appear once in the expanded audit-only matrix.
        self.assertEqual(sum(len(c["qualifications"]) for c in matrix["cells"]), len(self.records))
        self.assertTrue(all(c["live_admission"] == "separate_required" for c in matrix["cells"]))
        self.assertEqual(coverage([], expanded=True)["gaps"], 120)
        vision = [c for c in matrix["cells"] if c["role"] in {"ocr_text", "ocr_spatial"}]
        self.assertEqual(len(vision), 6)
        self.assertTrue(
            all(
                c["status"] == "scoped_offline_qualification"
                and c["live_admission"] == "separate_required"
                for c in vision
            )
        )
        legacy = coverage(self.records)
        self.assertGreaterEqual(len(legacy["unmapped_qualifications"]), 63)
        self.assertEqual(
            sum(len(c["qualifications"]) for c in legacy["cells"])
            + len(legacy["unmapped_qualifications"]),
            len(self.records),
        )
        self.assertFalse(matrix["unmapped_qualifications"])

    def test_recovery_v6_is_only_difficult_scoped_offline_evidence(self):
        rows = [r for r in self.records if r["model"] == "potbot-recovery-lexical-v6"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(
            (row["role"], row["difficulty"], row["passed"], row["case_count"]),
            ("failure_recovery", "complex", 52, 53),
        )
        self.assertGreaterEqual(row["wilson_lower_95"], 0.90)
        self.assertEqual(row["qualification_status"], "offline_qualified")
        cells = [
            c
            for c in coverage(self.records, expanded=True)["cells"]
            if c["role"] == "failure_recovery"
        ]
        self.assertEqual(
            {c["difficulty"]: c["status"] for c in cells},
            {
                "simple": "scoped_offline_qualification",
                "standard": "scoped_offline_qualification",
                "complex": "scoped_offline_qualification",
            },
        )
        self.assertTrue(all(c["live_admission"] == "separate_required" for c in cells))
