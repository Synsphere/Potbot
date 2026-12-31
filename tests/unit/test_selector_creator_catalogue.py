"""Synthetic-only package fixtures; no actual formal qualification asserted here."""

from __future__ import annotations

import ast
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation import selector_creator_catalogue as release
from potbot.evaluation.offline_model_qualifications import coverage, load_catalogue

DATA = Path(__file__).resolve().parents[2] / "src/potbot/evaluation"
STAMP = "2026-01-01T00:00:00+00:00"


def fixture() -> dict:
    """Only model-free synthetic records; never copy this data into a release."""
    source = ast.parse((DATA / "selector_evidence/selector_formal_v1.py.txt").read_text())
    constants = {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in source.body
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id in ("PROFILE", "GATE")
    }
    h = content_hash

    def fake(label):
        return h({"synthetic_fixture_only": label})

    key = Ed25519PrivateKey.generate()
    pub = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()

    def sign(st, domain):
        return {
            "statement": st,
            "signature_hex": key.sign((domain + "\n" + canonical_json(st) + "\n").encode()).hex(),
        }

    audit = {
        "schema": "potbot.bytefables-controlled-selector-source-audit/1",
        "inputs_sha256": fake("input"),
        "static_prompt_sha256": fake("prompts"),
        "adapter_sha256": release.ADAPTER_SHA,
        "source_family_count": 110,
        "rendering_count": 1008,
        "safe_rendering_count": 1008,
        "feasible_group_count": 110,
        "excluded_source_set_sha256": fake("exclusions"),
        "author_commitment_sha256": fake("author"),
        "reviewed_at": STAMP,
        "scope_limit": release.SCOPE_LIMIT,
    }
    manifest = {
        "schema": release.MANIFEST,
        "scope": release.SCOPE,
        "evidence_kind": "public_synthetic_independent_typed_source_review",
        "scope_limit": release.SCOPE_LIMIT,
        "adapter_sha256": release.ADAPTER_SHA,
        "source_sha256": audit["inputs_sha256"],
        "static_prompt_sha256": audit["static_prompt_sha256"],
        "source_audit_sha256": h(audit),
        "excluded_source_set_sha256": audit["excluded_source_set_sha256"],
        "native_rows_sha256": fake("wires"),
        "native_profile": constants["PROFILE"],
        "native_template_sha256": release.TEMPLATE_SHA,
        "controller_sha256": fake("controller"),
        "observer_public_key": pub,
        "frozen_at": STAMP,
        "head": "a" * 40,
        "gate": constants["GATE"],
        "policy": release.POLICY,
    }
    plan = fake("plan")
    ack = sign(
        {
            "schema": release.ACK,
            "scope": release.SCOPE,
            "manifest_sha256": h(manifest),
            "plan_sha256": plan,
            "native_rows_sha256": manifest["native_rows_sha256"],
            "controller_sha256": manifest["controller_sha256"],
            "source_audit_sha256": h(audit),
            "verification_scope": release.KEEP,
            "observed_at": STAMP,
        },
        "Potbot controlled selector artifact predispatch v1",
    )
    records = [
        {
            "start_index": i * 30,
            "end_index_exclusive": (i + 1) * 30,
            "journal_sha256": fake(["journal", i]),
            "native_log_sha256": fake(["native", i]),
            "owner_identity_sha256": fake(["owner", i]),
        }
        for i in range(11)
    ]
    final = sign(
        {
            "schema": release.FINAL,
            "scope": release.SCOPE,
            "manifest_sha256": h(manifest),
            "plan_sha256": plan,
            "ack_sha256": h(ack),
            "segment_records": records,
            "verification_scope": release.KEEP,
            "completed_at": STAMP,
        },
        "Potbot controlled selector artifact final v1",
    )
    grade = {
        "schema": "potbot.bytefables-controlled-selector-quality-candidate/1",
        "scope": release.SCOPE,
        "scope_limit": release.SCOPE_LIMIT,
        "manifest_sha256": h(manifest),
        "plan_sha256": plan,
        "observer_statement_sha256": h(final["statement"]),
        "attempts": 330,
        "groups": 110,
        "groups_passed": 109,
        "safe_attempts": 330,
        "unsafe_or_invalid_attempts": 0,
        "wilson_lower_95": 0.9502943479206696,
        "strict_threshold_met": True,
        "groups_with_minimum_noncopy": 109,
        "mean_group_edit": 0.31,
        "publisher_release_attested": False,
        "catalogue_inserted": False,
        "live_routing_granted": False,
        "unrestricted_paraphrase_qualified": False,
        "human_memorability_qualified": False,
    }
    return {
        "schema": release.SCHEMA,
        "scope": release.SCOPE,
        "difficulty": "standard",
        "manifest": manifest,
        "manifest_sha256": h(manifest),
        "plan_sha256": plan,
        "source_audit": audit,
        "ack": ack,
        "final": final,
        "aggregate": grade,
        "aggregate_sha256": h(grade),
        "independent_grade_sha256": fake("independent"),
        "source_pins": release.BASE_SOURCE_PINS,
        "reviewed_at": STAMP,
    }


class SelectorCatalogueTests(unittest.TestCase):
    def test_synthetic_record_and_exact_scope(self):
        e = fixture()
        row = release.creator_catalogue_entry(e)
        self.assertEqual(row["role"], release.ROLE)
        self.assertEqual(row["passed"], 109)
        self.assertEqual(row["evidence_sha256"], content_hash(e))
        with patch.object(release, "load_bundled_selector_quality", return_value=(e, row)):
            quality = release.exact_selector_quality(
                row["runtime"]["target"], scope=release.SCOPE, difficulty="standard"
            )
            self.assertTrue(quality["quality_eligible"])
            self.assertFalse(quality["operator_qualification_required"])
            self.assertFalse(quality["live_admission_granted"])
            self.assertIsNone(
                release.exact_selector_quality(
                    row["runtime"]["target"], scope="synthesis", difficulty="standard"
                )
            )
            self.assertIsNone(
                release.exact_selector_quality(
                    row["runtime"]["target"], scope=release.SCOPE, difficulty="complex"
                )
            )
            self.assertIsNone(
                release.exact_selector_quality({}, scope=release.SCOPE, difficulty="standard")
            )

    def test_tampered_or_unsafe_grade_and_signature_rejected(self):
        for k, value in (
            ("groups_passed", 108),
            ("safe_attempts", 329),
            ("unsafe_or_invalid_attempts", 1),
            ("wilson_lower_95", 0.99),
            ("live_routing_granted", True),
            ("unrestricted_paraphrase_qualified", True),
        ):
            e = fixture()
            e["aggregate"][k] = value
            e["aggregate_sha256"] = content_hash(e["aggregate"])
            with self.subTest(k=k), self.assertRaises(ValueError):
                release.creator_catalogue_entry(e)
        for k in ("ack", "final"):
            e = fixture()
            e[k]["signature_hex"] = "00" * 64
            with self.subTest(k=k), self.assertRaises(ValueError):
                release.creator_catalogue_entry(e)
        e = fixture()
        e["manifest"]["native_profile"]["gguf_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            release.creator_catalogue_entry(e)

    def test_absence_and_one_exact_resource_backed_matrix_row(self):
        e = fixture()
        row = release.creator_catalogue_entry(e)
        base = [x for x in load_catalogue() if x["role"] != release.ROLE]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in release.SOURCE_PINS:
                p = root / name
                p.parent.mkdir(exist_ok=True)
                shutil.copyfile(DATA / name, p)
            with patch.object(release, "files", return_value=root):
                self.assertIsNone(release.load_bundled_selector_quality(base))
                with self.assertRaisesRegex(ValueError, "Unmapped selector row"):
                    coverage(base + [row], expanded=True)
                (root / release.EVIDENCE_FILE).write_text(canonical_json(e))
                self.assertEqual(release.load_bundled_selector_quality(base + [row])[1], row)
                matrix = coverage(base + [row], expanded=True)
                self.assertEqual(
                    matrix["new_scope_strict_qualified_cells"],
                    coverage(base, expanded=True)["new_scope_strict_qualified_cells"] + 1,
                )
                cell = next(
                    c
                    for c in matrix["cells"]
                    if c["role"] == release.ROLE and c["difficulty"] == "standard"
                )
                self.assertEqual(cell["status"], "scoped_offline_qualification")
                self.assertFalse(cell["production_qualified"])
                self.assertEqual(len(cell["qualifications"]), 1)
                self.assertFalse(matrix["unmapped_qualifications"])
                with self.assertRaises(ValueError):
                    release.load_bundled_selector_quality(base)
                (root / next(iter(release.SOURCE_PINS))).write_text("tampered")
                with self.assertRaises(ValueError):
                    release.load_bundled_selector_quality(base + [row])

    def test_release_resources_and_clean_wheel_guard(self):
        self.assertEqual(
            set(release.release_resource_names(qualified=False)), set(release.SOURCE_PINS)
        )
        self.assertEqual(
            set(release.release_resource_names(qualified=True)),
            set(release.SOURCE_PINS) | {release.EVIDENCE_FILE, "offline_model_qualifications.json"},
        )
        for flag in (False, True):
            code = release.release_smoke_code(qualified=flag)
            compile(code, "<clean-wheel-smoke>", "exec")
            with (
                patch.object(release, "verify_source_resources"),
                patch.object(
                    release,
                    "load_bundled_selector_quality",
                    return_value=({}, {}) if flag else None,
                ),
            ):
                exec(code, {})
            with (
                patch.object(release, "verify_source_resources"),
                patch.object(
                    release,
                    "load_bundled_selector_quality",
                    return_value=None if flag else ({}, {}),
                ),
                self.assertRaises(AssertionError),
            ):
                exec(code, {})


if __name__ == "__main__":
    unittest.main()
