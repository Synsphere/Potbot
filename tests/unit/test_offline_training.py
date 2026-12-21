from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from potbot.training.lifecycle import prepare, run, verify
from potbot.training.runner import _tokenize


class TrainingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        base = self.root / "base"
        base.mkdir()
        (base / "config.json").write_text('{"model_type":"llama"}', encoding="utf-8")
        (base / "model.safetensors").write_bytes(b"base fixture")
        (self.root / "dataset.jsonl").write_text(
            '{"prompt":"Hello ","completion":"there"}\n', encoding="utf-8"
        )
        self.recipe = self.root / "recipe.json"
        self.write_recipe()

    def write_recipe(self, **overrides):
        self.recipe.write_text(
            json.dumps(
                {
                    "base": "base",
                    "dataset": "dataset.jsonl",
                    "output": "run",
                    "device": "cpu",
                    **overrides,
                }
            ),
            encoding="utf-8",
        )

    def test_subprocess_cli_validation_without_ml_dependencies(self):
        completed = subprocess.run(
            [sys.executable, "-m", "potbot.training", "validate", str(self.recipe)],
            capture_output=True,
            text=True,
            check=True,
        )
        value = json.loads(completed.stdout)
        self.assertEqual(value["dataset_rows"], 1)
        self.assertEqual(len(value["dataset_sha256"]), 64)
        self.assertFalse((self.root / "run").exists())

    def test_rejects_inline_surprises(self):
        for overrides in (
            {"method": "qlora"},
            {"output": "base/child"},
            {"steps": True},
            {"secret": "unknown"},
            {"base": "https://example.com/base"},
        ):
            with self.subTest(overrides=overrides):
                self.write_recipe(**overrides)
                with self.assertRaises(ValueError):
                    prepare(self.recipe)

    def test_rejects_unrecognized_dataset_fields(self):
        (self.root / "dataset.jsonl").write_text(
            '{"prompt":"a","completion":"b","extra":"c"}\n', encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "dataset line 1"):
            prepare(self.recipe)

    def test_held_out_data_is_distinct_and_hashed(self):
        validation = self.root / "validation.jsonl"
        self.write_recipe(validation_dataset=validation.name)
        validation.write_text('{"prompt":"hello","completion":"other answer"}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "overlap"):
            prepare(self.recipe)
        validation.write_text('{"prompt":"bye","completion":"friend"}', encoding="utf-8")
        plan = prepare(self.recipe).provenance()
        self.assertEqual(plan["validation_rows"], 1)
        self.assertNotEqual(plan["validation_sha256"], plan["dataset_sha256"])

    def test_full_training_requires_checkpoint_export_and_explicit_budget(self):
        for overrides in (
            {"method": "full"},
            {"export": "checkpoint"},
            {"method": "full", "export": "checkpoint"},
        ):
            self.write_recipe(**overrides)
            with self.assertRaises(ValueError):
                prepare(self.recipe)
        self.write_recipe(method="full", export="checkpoint", max_working_bytes=2**30)
        self.assertEqual(prepare(self.recipe).recipe.method, "full")

    def test_full_export_verifies_checkpoint_without_an_adapter(self):
        self.write_recipe(method="full", export="checkpoint", max_working_bytes=2**30)

        def fixture_train(job, path):
            checkpoint = path / "checkpoint"
            checkpoint.mkdir()
            (checkpoint / "config.json").write_text('{"model_type":"llama"}', encoding="utf-8")
            (checkpoint / "model.safetensors").write_bytes(b"full checkpoint fixture")
            return {"global_step": job.recipe.steps}

        job = prepare(self.recipe)
        with patch("potbot.training.runner.train", side_effect=fixture_train):
            result = run(job)
        self.assertEqual(result, verify(Path(job.recipe.output)))
        self.assertFalse((Path(job.recipe.output) / "adapter").exists())

    def test_immutable_export_with_verification(self):
        job = prepare(self.recipe)

        def fixture_train(job, path):
            adapter = path / "adapter"
            adapter.mkdir()
            (adapter / "adapter_config.json").write_text('{"peft_type":"LORA"}', encoding="utf-8")
            (adapter / "adapter_model.safetensors").write_bytes(b"adapter fixture")
            return {"global_step": job.recipe.steps}

        with patch("potbot.training.runner.train", side_effect=fixture_train):
            result = run(job)
            self.assertEqual(result, verify(Path(job.recipe.output)))
            with self.assertRaises(FileExistsError):
                run(job)
        (Path(job.recipe.output) / "adapter" / "adapter_model.safetensors").write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            verify(Path(job.recipe.output))

    def test_runner_failure_never_exposes_complete_artifact(self):
        with patch("potbot.training.runner.train", side_effect=RuntimeError("failed")):
            with self.assertRaisesRegex(RuntimeError, "failed"):
                run(prepare(self.recipe))
        with self.assertRaisesRegex(ValueError, "incomplete"):
            verify(self.root / "run")

    def test_tokenization_masks_context_and_never_truncates_silently(self):
        class Tokenizer(SimpleNamespace):
            def __call__(self, text, *, add_special_tokens):
                assert not add_special_tokens
                return {"input_ids": [ord(c) for c in text]}

        tokenizer = Tokenizer(bos_token_id=1, eos_token_id=2)
        self.assertEqual(
            _tokenize(tokenizer, "a", "bc", 5),
            {
                "input_ids": [1, 97, 98, 99, 2],
                "labels": [-100, -100, 98, 99, 2],
            },
        )
        with self.assertRaisesRegex(ValueError, "max_length"):
            _tokenize(tokenizer, "a", "bc", 4)
