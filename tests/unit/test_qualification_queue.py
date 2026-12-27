import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from potbot.domain.errors import InvalidInputError, StateMismatchError
from potbot.domain.model_specialization import MODEL_ROLES
from potbot.domain.serialization import canonical_json
from potbot.evaluation.adjudicator_benchmark import AdjudicatorPlan, run_adjudicator
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget
from potbot.evaluation.model_adapter_benchmark import AdapterPlan, run_adapter
from potbot.evaluation.offline_model_qualifications import load_catalogue
from potbot.evaluation.qualification_queue import PRIORITY, Trial, prepare_queue


def target(name="qwen3.5:2b", port=8771):
    return ModelTarget(
        name.replace(":", "-"),
        name,
        "loopback_openai",
        ("synthesis", "coding", "judge"),
        "test-pinned",
        base_url=f"http://127.0.0.1:{port}/v1",
        tier="small",
    )


class QualificationQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.catalogue = load_catalogue()

    def test_gaps_and_specialist_priority(self):
        trials = [
            Trial(target(), "reasoning", "simple"),
            Trial(target(), "coding", "standard"),
            Trial(target(), "tool_selection", "simple"),
            Trial(target(), "classification", "simple"),
            Trial(target(), "extraction", "simple", fixture="document_extraction"),
            Trial(target(), "adjudication", "standard", width=10),
        ]
        # A deliberately sparse catalogue exercises gap priority even after
        # the bundled audit matrix is fully covered.
        sparse = [
            r
            for r in self.catalogue
            if (r["role"], r["difficulty"]) != ("classification", "simple")
        ]
        report = prepare_queue(trials, self.root, catalogue=sparse)
        self.assertEqual(
            [e["role"] for e in report["entries"]],
            [
                "classification",
                "extraction",
                "tool_selection",
                "adjudication",
                "reasoning",
                "coding",
            ],
        )
        # A covered broad extraction cell is not a live or fixture-wide grant.
        extraction = next(e for e in report["entries"] if e["role"] == "extraction")
        self.assertTrue(extraction["has_scoped_cell_evidence"])
        self.assertFalse(extraction["live_graph_qualified"])
        self.assertEqual(extraction["stage"], "screen")
        self.assertEqual(report["next"]["stage"], "screen")
        judge = next(e for e in report["entries"] if e["role"] == "adjudication")
        self.assertEqual(judge["command"], "adjudicator-benchmark")
        self.assertEqual(json.loads(Path(judge["plan"]).read_text())["width"], 10)
        self.assertTrue(judge["has_scoped_cell_evidence"])
        # The two-way receipt is not admission for the ten-way trial.
        self.assertFalse(judge["live_graph_qualified"])

    def test_complete_catalogue_does_not_qualify_a_new_classification_configuration(self):
        trial = Trial(target(), "classification", "simple")
        report = prepare_queue([trial], self.root, catalogue=self.catalogue)
        self.assertFalse(report["unplanned_gaps"])
        entry = report["next"]
        self.assertEqual(entry["role"], "classification")
        self.assertEqual(entry["stage"], "screen")
        self.assertTrue(entry["has_scoped_cell_evidence"])
        self.assertFalse(entry["live_graph_qualified"])

    def test_all_live_roles_are_ordered_and_synthesis_advances(self):
        self.assertCountEqual(PRIORITY, MODEL_ROLES)
        trial = Trial(target(), "synthesis", "complex")
        initial = prepare_queue([trial], self.root, catalogue=[])
        self.assertEqual(initial["next"]["role"], "synthesis")
        self.assertEqual(initial["next"]["stage"], "screen")
        self.assertEqual(
            {r["difficulty"] for r in initial["unplanned_gaps"] if r["role"] == "synthesis"},
            {"simple", "standard"},
        )
        plan = trial.plan("screen")
        self.assertIsInstance(plan, AdapterPlan)
        cases = dict(plan.cases)

        def generate(model, packet):
            case = next(c for c in cases.values() if c.prompt == packet.user)
            return Generation(
                canonical_json(case.structured),
                1,
                10,
                1,
                returned_model=model.model,
                finish_reason="stop",
            )

        run_adapter(plan, Path(initial["next"]["output"]), generate)
        next_job = prepare_queue([trial], self.root, catalogue=[])["next"]
        self.assertEqual(next_job["screen_passed"], 12)
        self.assertEqual(next_job["stage"], "qualification")
        self.assertFalse(next_job["live_graph_qualified"])

    def test_active_or_held_lane_does_not_launch_another_trial(self):
        a = Trial(target(), "extraction", "simple")
        b = Trial(target(), "tool_selection", "simple")
        c = Trial(target(port=8772), "coding", "simple")
        prepare_queue([a, b, c], self.root, catalogue=[])
        folder = self.root / a.identity / "screen"
        folder.mkdir()
        (folder / "active.lock").touch()
        report = prepare_queue([a, b, c], self.root, catalogue=[])
        self.assertEqual(report["entries"][0]["status"], "active_or_unreconciled")
        self.assertEqual(report["next"]["role"], "coding")

    def test_regrades_journal_not_forged_cached_report(self):
        t = Trial(target(), "reasoning", "simple")
        first = prepare_queue([t], self.root, catalogue=[])
        entry = first["next"]
        plan = t.plan("screen")
        self.assertIsInstance(plan, AdapterPlan)
        cases = dict(plan.cases)

        def generate(model, packet):
            case = next(c for c in cases.values() if c.prompt == packet.user)
            ans = (
                canonical_json(case.structured)
                if case.structured is not None
                else str(case.expected)
            )
            return Generation(ans, 1, 10, 1, returned_model=model.model, finish_reason="stop")

        screen_dir = Path(entry["output"])
        run_adapter(plan, screen_dir, generate)
        (screen_dir / "report.json").write_text('{"adapted_passed": 0, "remaining": 0}')
        advanced = prepare_queue([t], self.root, catalogue=[])
        job = advanced["next"]
        self.assertEqual(job["screen_passed"], 12)
        self.assertEqual(job["stage"], "qualification")
        self.assertEqual(json.loads(Path(job["plan"]).read_text())["split"], "qualification")
        self.assertFalse(job["live_graph_qualified"])

    def test_false_screen_never_advances_and_tampering_rejected(self):
        t = Trial(target(), "reasoning", "simple")
        report = prepare_queue([t], self.root, catalogue=[])
        plan = t.plan("screen")
        self.assertIsInstance(plan, AdapterPlan)

        def generate(model, packet):
            return Generation("invalid", 1, 10, 1, returned_model=model.model, finish_reason="stop")

        path = Path(report["next"]["output"])
        run_adapter(plan, path, generate)
        (path / "report.json").write_text('{"adapted_passed":12,"remaining":0}')
        checked = prepare_queue([t], self.root, catalogue=[])
        self.assertIsNone(checked["next"])
        self.assertEqual(checked["entries"][0]["status"], "screen_below_gate")
        manifest = path / "manifest.json"
        doc = json.loads(manifest.read_text())
        doc["suite_sha256"] = "0" * 64
        manifest.write_text(json.dumps(doc))
        with self.assertRaises(StateMismatchError):
            prepare_queue([t], self.root, catalogue=[])

    def test_adjudication_screen_regraded_with_exact_width(self):
        t = Trial(target(), "adjudication", "simple", width=10)
        job = prepare_queue([t], self.root, catalogue=[])["next"]
        plan = t.plan("screen")
        self.assertIsInstance(plan, AdjudicatorPlan)
        cases = iter(plan.cases)

        def generate(model, packet):
            c = next(cases)
            q = c.question
            ans = canonical_json(q.structured) if q.structured is not None else str(q.expected)
            return Generation(ans, 1, 10, 1, returned_model=model.model, finish_reason="stop")

        run_adjudicator(plan, Path(job["output"]), generate)
        result = prepare_queue([t], self.root, catalogue=[])
        self.assertIsNotNone(result["next"], result["entries"])
        self.assertEqual(result["next"]["screen_passed"], 12)
        self.assertEqual(json.loads(Path(result["next"]["plan"]).read_text())["width"], 10)
        self.assertEqual(result["next"]["stage"], "qualification")

    def test_alias_does_not_duplicate_same_runtime(self):
        a = Trial(target(), "reasoning", "simple")
        b = Trial(replace(a.target, id="alias"), "reasoning", "simple")
        with self.assertRaises(InvalidInputError):
            prepare_queue([a, b], self.root, catalogue=[])

    def test_qualifying_schema_uses_same_execution_pin(self):
        t = Trial(target(), "reasoning", "simple")
        e = prepare_queue([t], self.root, catalogue=[])["next"]
        plan = t.plan("screen")
        self.assertIsInstance(plan, AdapterPlan)
        cases = dict(plan.cases)

        def generate(model, packet):
            c = next(c for c in cases.values() if c.prompt == packet.user)
            text = canonical_json(c.structured) if c.structured is not None else str(c.expected)
            return Generation(text, 1, 10, 1, returned_model=model.model, finish_reason="stop")

        run_adapter(plan, Path(e["output"]), generate, execution_pin="screen-pin")
        qual = prepare_queue([t], self.root, catalogue=[])["next"]
        self.assertEqual(qual["screen_execution_pin"], "screen-pin")
        qp = t.plan("qualification")
        self.assertIsInstance(qp, AdapterPlan)
        run_adapter(
            qp,
            Path(qual["output"]),
            lambda model, packet: Generation(
                "invalid", 1, 1, 1, returned_model=model.model, finish_reason="stop"
            ),
            max_new_cases=1,
            execution_pin="changed",
        )
        with self.assertRaises(StateMismatchError):
            prepare_queue([t], self.root, catalogue=[])

    def test_full_independent_pass_records_offline_qualification_without_runner(self):
        t = Trial(target(), "reasoning", "complex")
        first = prepare_queue([t], self.root, catalogue=[])["next"]

        def run_exact(plan, folder):
            cases = dict(plan.cases)

            def gen(model, packet):
                case = next(c for c in cases.values() if c.prompt == packet.user)
                answer = (
                    canonical_json(case.structured)
                    if case.structured is not None
                    else str(case.expected)
                )
                return Generation(
                    answer, 1, 10, 1, returned_model=model.model, finish_reason="stop"
                )

            run_adapter(plan, folder, gen)

        sp = t.plan("screen")
        self.assertIsInstance(sp, AdapterPlan)
        run_exact(sp, Path(first["output"]))
        advanced = prepare_queue([t], self.root, catalogue=[])["next"]
        qp = t.plan("qualification")
        self.assertIsInstance(qp, AdapterPlan)
        run_exact(qp, Path(advanced["output"]))
        result = prepare_queue([t], self.root, catalogue=[])
        self.assertIsNone(result["next"])
        self.assertEqual(result["entries"][0]["status"], "scoped_offline_qualified")
        self.assertFalse(result["entries"][0]["live_graph_qualified"])
        receipt = Path(result["entries"][0]["offline_qualification_receipt"])
        rows = load_catalogue(receipt)
        self.assertEqual(rows[0]["passed"], 53)
        self.assertEqual(rows[0]["artifact"]["kind"], "declared_runtime")
        self.assertEqual(rows[0]["role"], "reasoning")
        self.assertEqual(
            prepare_queue([t], self.root, catalogue=[])["offline_qualifications"], rows
        )

    def test_duplicate_rejected(self):
        t = Trial(target(), "reasoning", "simple")
        with self.assertRaises(InvalidInputError):
            prepare_queue([t, t], self.root, catalogue=[])
