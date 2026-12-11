"""Native filesystem controls; these never simulate or score a model response."""

import hashlib
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from potbot.domain.errors import CapabilityUnavailableError, StateMismatchError
from potbot.evaluation.native_research_inputs import (
    CACHE_NAME,
    prepare_runtime_cache,
    release_runtime_cache,
    require_host_staging_capacity,
)


class HostStagingCapacityControls(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get("POTBOT_TEMP_ROOT"))
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.model = {"id": "model", "runtime": "llama.cpp", "weights_bytes": 1000}
        self.plan = {
            "host_storage_capacity": {
                "free_space_path": str(self.root),
                "reserve_bytes": 500,
                "runtime_cache_bytes": 2000,
            }
        }

    def check(self, available):
        with patch("potbot.evaluation.native_research_inputs.shutil.disk_usage") as usage:
            usage.return_value.free = available
            return require_host_staging_capacity(self.root, self.model, self.plan)

    def test_full_host_refuses_staging_despite_large_virtual_disk(self):
        with self.assertRaises(CapabilityUnavailableError):
            self.check(1499)
        receipt = json.loads((self.root / "model-host-capacity.json").read_bytes())
        self.assertFalse(receipt["admitted"])
        self.assertFalse(receipt["virtual_disk_free_space_used_for_admission"])
        self.assertFalse((self.root / "models").exists())

    def test_reserve_is_retained_at_the_exact_admission_boundary(self):
        self.assertTrue(self.check(1500)["admitted"])

    def test_vllm_admission_accounts_for_runtime_and_checkpoint(self):
        self.model.update(
            runtime="vllm", checkpoint_receipt={"files": {"weights": {"bytes": 1000}}}
        )
        with self.assertRaises(CapabilityUnavailableError):
            self.check(3499)
        self.assertEqual(self.check(3500)["required_bytes"], 3500)

    def test_missing_host_capacity_contract_fails_closed(self):
        with self.assertRaises(StateMismatchError):
            require_host_staging_capacity(self.root, self.model, {})


@unittest.skipUnless(os.name == "posix", "requires native hardlinks and runtime symlinks")
class NativeRuntimeCacheControls(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get("POTBOT_TEMP_ROOT"))
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.root, self.runtime, self.bulk = base / "owned", base / "installed", base / "bulk"
        for path in (self.root, self.runtime, self.bulk):
            path.mkdir()
        (self.runtime / "small.py").write_bytes(b"installed local runtime\n")
        (self.bulk / "used.so").write_bytes(b"referenced installed library\n")
        (self.bulk / "unused.so").write_bytes(b"must not be fetched\n")
        (self.runtime / "used.so").symlink_to(self.bulk / "used.so")
        (self.runtime / "alias.py").symlink_to("small.py")
        self.info = {"runtime": str(self.runtime), "bulk_packages": str(self.bulk)}
        self.copied = []

    def copy(self, source, target, **kwargs):
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        self.copied.append(source.name)
        return {
            "source": str(source),
            "native": str(target),
            "bytes": target.stat().st_size,
            "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        }

    def prepare(self):
        return prepare_runtime_cache(self.root, self.info, self.copy)

    def test_local_namespace_and_referenced_bytes_are_preserved(self):
        receipt = self.prepare()
        cache = self.root / "models/runtime" / CACHE_NAME
        self.assertEqual(self.copied, ["used.so"])
        self.assertEqual(receipt["local_files"], 1)
        self.assertEqual(receipt["referenced_bulk_files"], 1)
        self.assertEqual(
            (cache / "packages/used.so").read_bytes(), (self.bulk / "used.so").read_bytes()
        )
        self.assertTrue((cache / "packages/small.py").samefile(cache / "bulk/small.py"))
        self.assertFalse((cache / "packages/small.py").samefile(self.runtime / "small.py"))
        self.assertEqual(
            (cache / "bulk/alias.py").read_bytes(), (self.runtime / "small.py").read_bytes()
        )
        self.assertFalse((cache / "bulk/unused.so").exists())
        self.assertEqual(os.readlink(self.runtime / "used.so"), str(self.bulk / "used.so"))

    def test_bulk_compiler_executes_with_installed_bits_and_no_unsafe_write_bits(self):
        (self.bulk / "used.so").chmod(0o777)
        receipt = self.prepare()
        native = self.root / "models/runtime" / CACHE_NAME / "bulk/used.so"
        self.assertEqual(native.stat().st_mode & 0o7777, 0o755)
        self.assertEqual(receipt["bulk_copies"][0]["source_permission_mode"], 0o777)
        self.assertEqual(receipt["bulk_copies"][0]["native_permission_mode"], 0o755)
        self.assertEqual((self.bulk / "used.so").stat().st_mode & 0o7777, 0o777)

    def test_absolute_escape_fails_without_ready_marker(self):
        (self.runtime / "escape").symlink_to(self.root / "private")
        with self.assertRaises(StateMismatchError):
            self.prepare()
        self.assertFalse((self.root / "models/runtime" / CACHE_NAME / "native-copy.json").exists())

    def test_relative_escape_fails_closed(self):
        (self.runtime / "escape").symlink_to("../owned")
        with self.assertRaises(StateMismatchError):
            self.prepare()

    def test_corrupt_bulk_readback_is_rejected(self):
        def corrupt(source, target, **kwargs):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"corrupt")
            return {"bytes": 7, "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}

        with self.assertRaises(StateMismatchError):
            prepare_runtime_cache(self.root, self.info, corrupt)

    def test_unverified_shutdown_prevents_release(self):
        self.prepare()
        directory = self.root / "output/model"
        directory.mkdir(parents=True)
        (directory / "runtime-shutdown.json").write_text(json.dumps({"exit_verified": False}))
        with self.assertRaises(StateMismatchError):
            release_runtime_cache(self.root, self.info, directory)
        self.assertTrue((self.root / "models/runtime" / CACHE_NAME).is_dir())

    def test_verified_release_preserves_installed_originals(self):
        self.prepare()
        directory = self.root / "output/model"
        directory.mkdir(parents=True)
        (directory / "runtime-shutdown.json").write_text(json.dumps({"exit_verified": True}))
        release_runtime_cache(self.root, self.info, directory)
        self.assertFalse((self.root / "models/runtime" / CACHE_NAME).exists())
        self.assertEqual((self.runtime / "small.py").read_bytes(), b"installed local runtime\n")
        self.assertEqual((self.bulk / "used.so").read_bytes(), b"referenced installed library\n")


if __name__ == "__main__":
    unittest.main()
