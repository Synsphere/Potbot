from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from potbot.domain.model_specialization import MODEL_ROLES
from potbot.training.continual import Ledger, _hash, checkpoint_sha256


class ContinualTrainingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.ledger = Ledger(self.root / "ledger")
        self.base = self.root / "base"
        self.base.mkdir()
        (self.base / "config.json").write_text('{"model_type":"llama"}', encoding="utf-8")
        (self.base / "model.safetensors").write_bytes(b"fixture base")

    def example(self, n, **overrides):
        return {
            "event_id": f"test-{n}",
            "prompt": f"prompt {n}",
            "completion": "answer",
            "role": "coding",
            "scope": "synthetic exact fixes",
            "difficulty": "complex",
            "split": "train",
            "lineage_sha256": f"{n:064x}",
            "evidence_sha256": "a" * 64,
            "verifier": "synthetic test",
            "verification": "verified-oracle",
            "source": "test case",
            "retention": "public-synthetic",
            **overrides,
        }

    def capability(self, **overrides):
        return {
            "model": "fixture",
            "backend": "transformers",
            "base": str(self.base),
            "base_sha256": checkpoint_sha256(self.base),
            "role": "coding",
            "scope": "synthetic exact fixes",
            "difficulty": "complex",
            "supported_methods": ["lora", "full"],
            "method": "lora",
            "recipe": {"device": "cpu"},
            "min_new_examples": 2,
            "min_validation_examples": 1,
            "enabled": True,
            **overrides,
        }

    def fixture_runner(self, cap, output, train, validation):
        self.assertEqual(cap["recipe"], {"device": "cpu"})
        self.assertEqual(len(train.read_text().splitlines()), 2)
        self.assertEqual(len(validation.read_text().splitlines()), 1)
        self.assertNotIn("qualification", train.read_text())
        output.mkdir()
        (output / "candidate.bin").write_bytes(b"fixture candidate")
        return checkpoint_sha256(output)

    def enable_fixture_runner(self):
        self.ledger.executors["transformers"] = self.fixture_runner
        self.ledger.checkers["transformers"] = checkpoint_sha256
        patches = patch.object(Ledger, "dependencies_available", return_value=True)
        patches.start()
        self.addCleanup(patches.stop)

    def seed(self):
        self.ledger.register(self.capability())
        self.ledger.retain(self.example(1))
        self.ledger.retain(self.example(2))
        self.ledger.retain(self.example(3, split="validation"))

    def test_retain_requires_review_and_permission(self):
        for override in ({"verification": "model-generated"}, {"retention": "no-retain"}):
            with self.assertRaises(ValueError):
                self.ledger.retain(self.example(1, **override))
        self.assertEqual(self.ledger.status()["examples"], {})

    def test_dedup_conflicts_and_lineage_fence(self):
        row = self.example(1)
        self.assertTrue(self.ledger.retain(row)["retained"])
        self.assertFalse(self.ledger.retain(row)["retained"])
        self.assertFalse(
            self.ledger.retain({**row, "event_id": "duplicate", "prompt": " PROMPT  1 "})[
                "retained"
            ]
        )
        for other in (
            {**row, "completion": "changed"},
            self.example(2, prompt="prompt 1", completion="wrong"),
            self.example(3, lineage_sha256=row["lineage_sha256"], split="validation"),
            self.example(4, prompt="prompt 1", split="qualification"),
        ):
            with self.assertRaises(ValueError):
                self.ledger.retain(other)
        self.assertEqual(self.ledger.status()["examples"], {"train": 1})

    def test_missing_or_unsupported_backends_are_visible(self):
        self.ledger.register(self.capability(backend="hosted-provider", base="remote:model"))
        self.ledger.register(self.capability(base=str(self.root / "missing")))
        self.ledger.register(self.capability(enabled=False))
        self.assertEqual(
            {r["state"] for r in self.ledger.plan()},
            {"disabled", "base_unavailable", "unsupported_backend"},
        )

    def test_actual_trainer_handoff_and_candidate_pin(self):
        self.enable_fixture_runner()
        self.seed()
        job = self.ledger.plan()[0]["job_id"]
        self.assertEqual(self.ledger.plan()[0]["job_id"], job)
        # New retained data cannot alter a sealed training snapshot.
        self.ledger.retain(self.example(4))
        result = self.ledger.execute(job)
        self.assertFalse(result["routing_authority"])
        with self.assertRaises(ValueError):
            self.ledger.execute(job)
        self.assertEqual(self.ledger.plan()[0]["state"], "awaiting_examples")
        self.ledger.retain(self.example(5))
        next_job = self.ledger.plan()[0]["job_id"]
        self.assertNotEqual(next_job, job)
        (Path(result["output"]) / "candidate.bin").write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.ledger.seal_qualification(job)

    def test_pin_changed_base_fails_without_training(self):
        self.enable_fixture_runner()
        self.seed()
        job = self.ledger.plan()[0]["job_id"]
        (self.base / "model.safetensors").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.ledger.execute(job)
        self.assertEqual(self.ledger.status()["jobs"][0]["state"], "failed")
        with self.assertRaises(ValueError):
            self.ledger.execute(job)

    def test_interrupted_job_fenced(self):
        self.enable_fixture_runner()
        self.seed()
        job = self.ledger.plan()[0]["job_id"]
        with patch.dict(
            self.ledger.executors,
            {"transformers": lambda *_: (_ for _ in ()).throw(KeyboardInterrupt())},
        ):
            with self.assertRaises(KeyboardInterrupt):
                self.ledger.execute(job)
        self.assertEqual(self.ledger.plan()[0]["state"], "running")
        with self.assertRaises(ValueError):
            self.ledger.execute(job)
        self.ledger.abandon(job)
        self.assertEqual(self.ledger.status()["jobs"][0]["state"], "failed")
        self.assertEqual(self.ledger.plan()[0]["state"], "awaiting_examples")

    def test_qualification_is_fresh_sealed_and_never_promotes(self):
        self.enable_fixture_runner()
        self.seed()
        job = self.ledger.plan()[0]["job_id"]
        self.ledger.execute(job)
        for n in range(100, 153):
            self.ledger.retain(self.example(n, split="qualification"))
        suite = self.ledger.seal_qualification(job)
        self.assertEqual(len(suite["cases"]), 53)
        self.assertEqual(suite, self.ledger.seal_qualification(job))
        self.assertNotIn("completion", suite["cases"][0])
        report = {
            "suite_sha256": suite["suite_sha256"],
            "artifact_sha256": suite["artifact_sha256"],
            "evaluator": "independent test",
            "responses": {row["id"]: "answer" for row in suite["cases"]},
        }
        result = self.ledger.record_qualification(job, report)
        self.assertTrue(result["gate_passed"])
        self.assertFalse(result["routing_authority"])
        self.assertEqual(result, self.ledger.record_qualification(job, report))
        report["responses"][suite["cases"][0]["id"]] = "wrong"
        with self.assertRaisesRegex(ValueError, "already sealed"):
            self.ledger.record_qualification(job, report)

    def test_deterministic_verifier_intake_not_model_assertion(self):
        case = {
            "id": "dev-1",
            "role": "coding",
            "task": "What is the answer?",
            "grader": "exact_text",
            "expected": "42",
            "split": "development",
        }
        event = {
            "case": case,
            "case_sha256": _hash(case),
            "response": "42",
            "event_id": "verified-case",
            "scope": "synthetic fixes",
            "difficulty": "complex",
            "retention": "public-synthetic",
            "source": "local development verifier",
        }
        self.assertTrue(self.ledger.retain_checked_case(event)["retained"])
        with self.assertRaises(ValueError):
            self.ledger.retain_checked_case({**event, "response": "I verified this myself"})
        heldout = {**case, "split": "holdout"}
        with self.assertRaises(ValueError):
            self.ledger.retain_checked_case(
                {**event, "case": heldout, "case_sha256": _hash(heldout)}
            )

    def test_cli_retention_register_status(self):
        event = self.root / "event.json"
        event.write_text(json.dumps(self.example(1)), encoding="utf-8")
        cap = self.root / "capability.json"
        cap.write_text(json.dumps(self.capability()), encoding="utf-8")

        def call(*args):
            return json.loads(
                subprocess.check_output(
                    [
                        sys.executable,
                        "-m",
                        "potbot.training",
                        "continual",
                        "--store",
                        str(self.root / "ledger"),
                        *args,
                    ],
                    text=True,
                )
            )

        self.assertTrue(call("retain", str(event))["retained"])
        self.assertTrue(call("register", str(cap))["backend_implemented"])
        self.assertEqual(call("status")["examples"], {"train": 1})
        self.assertFalse(call("status")["routing_authority"])

    def test_cycle_reingests_trusted_events_and_plans_once(self):
        self.enable_fixture_runner()
        self.ledger.register(self.capability())
        batch = [
            {"kind": "reviewed", "event": self.example(n, split=split)}
            for n, split in ((1, "train"), (2, "train"), (3, "validation"))
        ]
        first = self.ledger.cycle(batch, plan_only=True)
        self.assertTrue(all(row["retained"] for row in first["intake"]))
        self.assertEqual(first["executions"], [])
        second = self.ledger.cycle(batch, plan_only=True)
        self.assertTrue(all(not row["retained"] for row in second["intake"]))
        self.assertEqual(first["planned"][0]["job_id"], second["planned"][0]["job_id"])
        self.assertEqual(len(self.ledger.cycle(batch)["executions"]), 1)
        self.assertEqual(self.ledger.cycle(batch)["executions"], [])

    def test_real_linear_specialist(self):
        try:
            import sklearn  # noqa: F401
        except ImportError:
            self.skipTest("Optional numeric specialist trainer unavailable")
        base = self.root / "corpus.txt"
        base.write_text(
            "\n".join(f"{role}|Perform {role} carefully and independently" for role in MODEL_ROLES),
            encoding="utf-8",
        )
        cap = self.capability(
            base=str(base),
            base_sha256=checkpoint_sha256(base),
            backend="linear-role",
            supported_methods=["full"],
            method="full",
            recipe={},
            role="classification",
        )
        self.ledger.register(cap)
        for n, split in ((1, "train"), (2, "train"), (3, "validation")):
            self.ledger.retain(
                self.example(n, role="classification", completion="reasoning", split=split)
            )
        result = self.ledger.cycle()
        output = Path(result["executions"][0]["output"])
        self.assertTrue((output / "checkpoint.json").is_file())
        self.assertEqual(checkpoint_sha256(output), result["executions"][0]["artifact_sha256"])
        self.assertFalse(result["routing_authority"])


if __name__ == "__main__":
    unittest.main()
