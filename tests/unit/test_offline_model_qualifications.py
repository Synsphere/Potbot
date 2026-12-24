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

    def test_bundled_nine_records_without_installation(self):
        self.assertEqual(len(self.records), 9)
        self.assertEqual(
            [(r["role"], r["difficulty"], r["passed"]) for r in self.records],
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
            ],
        )
        self.assertTrue(all("installation_status" not in r for r in self.records))

    def test_qwen_profiles_are_distinct_scoped_receipts(self):
        qwen = [
            r for r in self.records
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
        self.assertEqual(len(cell["qualifications"]), 3)
        self.assertEqual(cell["live_admission"], "separate_required")

    def test_qwen_planning_qualifies_only_scoped_medium_and_complex(self):
        planning = [r for r in self.records if r["role"] == "planning"]
        self.assertEqual(len(planning), 2)
        self.assertEqual({r["specialization"] for r in planning}, {"planning:routing"})
        self.assertEqual(
            {r["difficulty"]: (r["passed"], r["case_count"]) for r in planning},
            {"standard": (109, 110), "complex": (53, 53)},
        )
        self.assertTrue(all(r["runtime"]["io_profile"] == "qwen35-native-chat-v1" for r in planning))
        cells = {c["difficulty"]: c for c in coverage(self.records)["cells"] if c["role"] == "planning"}
        self.assertEqual(cells["simple"]["status"], "gap")
        for difficulty in ("standard", "complex"):
            self.assertEqual(cells[difficulty]["status"], "scoped_offline_qualification")
            self.assertEqual(cells[difficulty]["live_admission"], "separate_required")

    def test_extraction_receipt_is_scoped_to_verified_record(self):
        rows = [r for r in self.records if r["role"] == "extraction"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["specialization"], "extraction:verified_record_v2")
        self.assertEqual(row["runtime"]["io_profile"], "semantic-record-v1")
        self.assertEqual((row["case_count"], row["passed"]), (53, 52))
        self.assertGreaterEqual(row["wilson_lower_95"], .90)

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
        self.assertEqual(len(result["entries"]), 9)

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
        self.assertEqual(matrix["cell_count"], 30)
        self.assertEqual(matrix["cells_with_scoped_qualification"], 7)
        self.assertEqual(matrix["gaps"], 23)
        self.assertEqual(matrix["gaps_by_difficulty"], {"simple": 7, "standard": 9, "complex": 7})
        cell = next(
            c for c in matrix["cells"] if c["role"] == "evaluation" and c["difficulty"] == "complex"
        )
        self.assertEqual(cell["status"], "scoped_offline_qualification")
        self.assertEqual(
            cell["qualifications"][0]["specialization"], "binary document/claim factual support"
        )
        self.assertEqual(cell["live_admission"], "separate_required")
        self.assertEqual(coverage([])["gaps"], 30)

    def test_multiple_candidates_do_not_inflate_covered_cells(self):
        second = copy.deepcopy(self.records[0])
        second["model"] = "another-pinned-model"
        matrix = coverage([*self.records, second])
        self.assertEqual(matrix["cells_with_scoped_qualification"], 7)
        cell = next(
            c for c in matrix["cells"] if c["role"] == "reasoning" and c["difficulty"] == "simple"
        )
        self.assertEqual(len(cell["qualifications"]), 2)
