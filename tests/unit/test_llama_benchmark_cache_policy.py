"""Model-free native cache policy regression tests."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from potbot.evaluation.llama_benchmark_cache_policy import (
    ARGS,
    BenchmarkCachePolicy,
    CacheLogGuard,
)
from potbot.evaluation.sandbox_llama_runtime import LlamaSandboxSettings, SandboxLlamaServer

HELP = b"-cram, --cache-ram N  cache size\n-ctxcp, --ctx-checkpoints N\n--cache-prompt, --no-cache-prompt  cache switch\n"
DISABLED = b"I srv load_model: prompt cache is disabled - use --cache-ram N\nI srv load_model: context checkpoints disabled\n"


def policy(help_bytes: bytes = HELP) -> BenchmarkCachePolicy:
    return BenchmarkCachePolicy("a" * 64, hashlib.sha256(help_bytes + b"\0").hexdigest())


class TestCachePolicy(unittest.TestCase):
    def test_explicit_schema_and_legacy(self):
        self.assertIsNone(BenchmarkCachePolicy.parse(None))
        self.assertEqual(BenchmarkCachePolicy.parse(policy().descriptor()), policy())
        for bad in (
            {},
            {**policy().descriptor(), "extra": True},
            {**policy().descriptor(), "schema": "legacy"},
            {**policy().descriptor(), "binary_sha256": "A" * 64},
        ):
            with self.assertRaises(ValueError):
                BenchmarkCachePolicy.parse(bad)

    def test_exact_help_required(self):
        self.assertEqual(policy().verify_help(HELP, b"", 0)["supported_options"], list(ARGS[::2]))
        for bad in (
            HELP.replace(b"--ctx-checkpoints", b"--ctx-checkpoints-extra"),
            HELP.replace(b"-ctxcp, --ctx-checkpoints N", b"mention --ctx-checkpoints"),
        ):
            with self.assertRaises(ValueError):
                policy(bad).verify_help(bad, b"", 0)
        with self.assertRaises(ValueError):
            policy().verify_help(HELP + b"\n", b"", 0)
        with self.assertRaises(ValueError):
            policy().verify_help(HELP, b"", 1)

    def test_flags_and_wire_exact(self):
        self.assertEqual(
            policy().command(["llama-server", "--offline"]), ["llama-server", "--offline", *ARGS]
        )
        for conflicting in (
            "--cache-ram=4",
            "-cram",
            "--cache-prompt",
            "--no-cache-prompt",
            "--swa-checkpoints",
        ):
            with self.assertRaises(ValueError):
                policy().command(["llama-server", conflicting])
        policy().verify_wire({"cache_prompt": False})
        for payload in ({}, {"cache_prompt": True}, {"cache_prompt": 0}, None):
            with self.assertRaises(ValueError):
                policy().verify_wire(payload)

    def test_log_startup_then_growth(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "native.log"
            path.write_bytes(DISABLED)
            guard = CacheLogGuard(path)
            self.assertTrue(guard.check()["context_checkpoints_disabled"])
            with path.open("ab") as stream:
                stream.write(b"I srv update: cache state: 0 prompts, 0.000 MiB\n")
            self.assertFalse(guard.check()["growth_observed"])
            with path.open("ab") as stream:
                stream.write(b"I slot create_check: created context check")
            guard.check()
            with path.open("ab") as stream:
                stream.write(b"point 1 of 32\n")
            with self.assertRaises(ValueError):
                guard.check()
            with self.assertRaises(ValueError):
                guard.check()  # A consumed violating log interval must never become valid.

    def test_missing_positive_or_growth_or_replaced_log(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "native.log"
            for data in (
                b"ready\n",
                DISABLED + b"cache state: 2 prompts, 160.000 MiB\n",
                DISABLED + b"saving prompt with length 100\n",
            ):
                path.write_bytes(data)
                with self.assertRaises(ValueError):
                    CacheLogGuard(path).check()
            path.write_bytes(DISABLED)
            guard = CacheLogGuard(path)
            guard.check()
            path.unlink()
            path.write_bytes(b"")
            with self.assertRaises(ValueError):
                guard.check()

    def test_sandbox_command_legacy_and_opt_in(self):
        server = SandboxLlamaServer.__new__(SandboxLlamaServer)
        server.runtime = Path("/runtime")
        server.executable = Path("/runtime/llama-server")
        server.settings = LlamaSandboxSettings()
        server.alias = "test"
        server.adapter = None
        legacy = server._command()
        self.assertNotIn("--cache-ram", legacy)
        server.benchmark_cache_policy = policy()
        self.assertEqual(server._command(), [*legacy, *ARGS])

    def test_capability_failure_never_launches_model(self):
        server = SandboxLlamaServer.__new__(SandboxLlamaServer)
        server.benchmark_cache_policy = policy()
        with (
            patch.object(server, "_cache_capability", side_effect=ValueError("unsupported")),
            patch.object(server, "_launch") as launch,
        ):
            with self.assertRaisesRegex(Exception, "unsupported"):
                server.start()
            launch.assert_not_called()

    def test_generation_entrypoint_legacy_and_opt_in_wire(self):
        from potbot.evaluation.local_campaign import generate_packet

        class FakeServer:
            def __init__(self, selected):
                self.benchmark_cache_policy = selected
                self.calls = []

            def request(self, method, path, payload, timeout=90):
                self.calls.append((path, payload))
                if path == "/apply-template":
                    return {"prompt": "x"}
                if path == "/tokenize":
                    return {"tokens": [1]}
                return {"model": "test"}

        packet = {"messages": [{"role": "user", "content": "x"}], "seed": 1, "max_tokens": 32}
        legacy, selected = FakeServer(None), FakeServer(policy())
        generate_packet(legacy, "test", "llama.cpp", packet)
        generate_packet(selected, "test", "llama.cpp", packet)
        self.assertNotIn("cache_prompt", legacy.calls[-1][1])
        self.assertIs(selected.calls[-1][1]["cache_prompt"], False)
        self.assertEqual(
            {k: v for k, v in selected.calls[-1][1].items() if k != "cache_prompt"},
            legacy.calls[-1][1],
        )

    def test_explicit_wire_preflight_no_socket(self):
        server = SandboxLlamaServer.__new__(SandboxLlamaServer)
        server.benchmark_cache_policy = policy()
        with patch("potbot.evaluation.sandbox_llama_runtime._UnixConnection") as connection:
            with self.assertRaisesRegex(Exception, "cache_prompt:false"):
                server._request_json("POST", "/v1/chat/completions", {}, timeout=1)
            connection.assert_not_called()


if __name__ == "__main__":
    unittest.main()
