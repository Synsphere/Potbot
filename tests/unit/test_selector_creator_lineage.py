"""Synthetic continuation fixtures only. No real grade, key or positive record."""

from __future__ import annotations

import copy
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from potbot.domain.serialization import canonical_json
from potbot.domain.serialization import content_hash as h
from potbot.evaluation import selector_creator_catalogue as base
from potbot.evaluation import selector_creator_lineage as lineage
from potbot.evaluation.offline_model_qualifications import coverage, load_catalogue
from tests.unit.test_selector_creator_catalogue import fixture


def synthetic_lineage():
    """Return synthetic record, synthetic pins, and an ephemeral test signer."""
    clean = fixture()
    m = clean["manifest"]
    key = Ed25519PrivateKey.generate()
    m["observer_public_key"] = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()

    def sign(st, domain):
        return {
            "statement": st,
            "signature_hex": key.sign((domain + "\n" + canonical_json(st) + "\n").encode()).hex(),
        }

    def fake(label):
        return h({"synthetic_lineage_test_only": label})

    original_plan = fake("plan")
    oa = sign(
        {
            "schema": base.ACK,
            "scope": base.SCOPE,
            "manifest_sha256": h(m),
            "plan_sha256": original_plan,
            "native_rows_sha256": m["native_rows_sha256"],
            "controller_sha256": m["controller_sha256"],
            "source_audit_sha256": m["source_audit_sha256"],
            "verification_scope": base.KEEP,
            "observed_at": "2026-01-01T00:00:01+00:00",
        },
        "Potbot controlled selector artifact predispatch v1",
    )
    stop = {
        "phase": "stopped",
        "error_kind": "InvalidInputError",
        "error": "Publisher exact device or GPU resource guard failed",
        "time": "2026-01-01T01:00:01+00:00",
    }
    cleanup = {
        "phase": "cleanup",
        "owned_pid": 7,
        "owned_pid_absent": True,
        "model_listeners": [],
        "settled": 14,
        "time": "2026-01-01T01:00:00+00:00",
    }

    def records(edges, kind):
        return [
            {
                "start_index": a,
                "end_index_exclusive": b,
                "journal_sha256": fake([kind, i, "journal"]),
                "native_log_sha256": fake([kind, i, "native"]),
                "owner_identity_sha256": fake([kind, i, "owner"]),
            }
            for i, (a, b) in enumerate(zip(edges, edges[1:], strict=False))
        ]

    prefix = records([0, 30, 60, 90, 120, 150, 164], "prefix")
    suffix = records([164, 194, 224, 254, 284, 314, 330], "suffix")
    pins = {
        "original_manifest_sha256": h(m),
        "original_plan_sha256": original_plan,
        "original_ack_sha256": h(oa),
        "original_controller_sha256": m["controller_sha256"],
        "original_verifier_sha256": base.BASE_SOURCE_PINS[
            "selector_evidence/selector_formal_v1.py.txt"
        ],
        "continuation_controller_sha256": fake("new controller"),
        "continuation_verifier_sha256": base.CONTINUATION_SOURCE_PINS[
            "selector_evidence/selector_continuation_v1.py.txt"
        ],
        "proposal_sha256": fake("proposal"),
        "fresh_guard_proof_sha256": fake("guard"),
        "prefix_records_sha256": h(prefix),
        "stopped_event_sha256": h(stop),
        "terminal_cleanup_sha256": h(cleanup),
        "native_rows_sha256": m["native_rows_sha256"],
        "suffix_rows_sha256": fake("suffix rows"),
        "stopped_journal_sha256": prefix[-1]["journal_sha256"],
        "stopped_native_log_sha256": prefix[-1]["native_log_sha256"],
    }
    cm = {
        k: v
        for k, v in pins.items()
        if k not in ("stopped_journal_sha256", "stopped_native_log_sha256")
    }
    cm.update(
        {
            "schema": lineage.MANIFEST,
            "scope": base.SCOPE,
            "start_index": 164,
            "end_index_exclusive": 330,
            "profile_sha256": base.PROFILE_SHA,
            "frozen_at": "2026-01-01T02:00:00+00:00",
        }
    )
    pins["continuation_manifest_sha256"] = h(cm)
    ast = {
        k: cm[k]
        for k in (
            "original_manifest_sha256",
            "original_plan_sha256",
            "original_ack_sha256",
            "prefix_records_sha256",
            "stopped_event_sha256",
            "fresh_guard_proof_sha256",
            "continuation_controller_sha256",
            "continuation_verifier_sha256",
            "suffix_rows_sha256",
        )
    }
    ast.update(
        {
            "schema": lineage.ACK,
            "scope": base.SCOPE,
            "continuation_manifest_sha256": h(cm),
            "verification_scope": base.KEEP,
            "observed_at": "2026-01-01T02:00:01+00:00",
        }
    )
    ca = sign(ast, "Potbot controlled selector continuation artifact predispatch v1")
    pins["continuation_ack_sha256"] = h(ca)
    final = sign(
        {
            "schema": lineage.FINAL,
            "scope": base.SCOPE,
            "continuation_manifest_sha256": h(cm),
            "continuation_ack_sha256": h(ca),
            "original_manifest_sha256": h(m),
            "original_plan_sha256": original_plan,
            "original_ack_sha256": h(oa),
            "original_prefix_records": prefix,
            "suffix_records": suffix,
            "verification_scope": base.KEEP,
            "completed_at": "2026-01-01T03:00:00+00:00",
        },
        "Potbot controlled selector continuation artifact final v1",
    )
    grade = clean["aggregate"]
    del grade["manifest_sha256"], grade["plan_sha256"]
    grade.update(
        {
            "schema": lineage.GRADE,
            "original_manifest_sha256": h(m),
            "original_plan_sha256": original_plan,
            "continuation_manifest_sha256": h(cm),
            "continuation_ack_sha256": h(ca),
            "observer_statement_sha256": h(final["statement"]),
            "original_attempts": 164,
            "continuation_attempts": 166,
        }
    )
    record = {
        "schema": lineage.SCHEMA,
        "scope": base.SCOPE,
        "difficulty": "standard",
        "original_manifest": m,
        "original_ack": oa,
        "source_audit": clean["source_audit"],
        "continuation_manifest": cm,
        "continuation_ack": ca,
        "continuation_final": final,
        "original_stop": stop,
        "original_cleanup": cleanup,
        "aggregate": grade,
        "aggregate_sha256": h(grade),
        "independent_grade_sha256": fake("independent verification"),
        "source_pins": base.SOURCE_PINS,
        "reviewed_at": "2026-01-01T03:01:00+00:00",
    }
    return record, pins, sign


class SelectorContinuationTests(unittest.TestCase):
    def test_no_actual_qualification_and_synthetic_fixture_cannot_match_real_pins(self):
        e, pins, _ = synthetic_lineage()
        with self.assertRaises(ValueError):
            base.creator_catalogue_entry(e)
        catalogue_before = load_catalogue()
        result = coverage(catalogue_before, expanded=True)
        selector_cells = [cell for cell in result["cells"] if cell["role"] == base.ROLE]
        self.assertEqual(len(selector_cells), 3)
        self.assertTrue(all(not cell["qualifications"] for cell in selector_cells))
        with patch.object(lineage, "A1_PINS", pins):
            row = base.creator_catalogue_entry(e)
            self.assertEqual(row["passed"], 109)
            self.assertEqual(row["case_count"], 110)
            self.assertEqual(row["role"], base.ROLE)
            self.assertIn("original hard resource stop preserved", row["limitations"][1])
        self.assertEqual(load_catalogue(), catalogue_before)

    def test_original_stop_and_cleanup_cannot_be_stripped(self):
        e, pins, _ = synthetic_lineage()
        with patch.object(lineage, "A1_PINS", pins):
            for k in ("original_stop", "original_cleanup"):
                altered = copy.deepcopy(e)
                altered[k] = {}
                with self.subTest(key=k), self.assertRaises(ValueError):
                    base.creator_catalogue_entry(altered)

    def test_signed_wrong_suffix_or_repeated_owner_is_rejected(self):
        e, pins, sign = synthetic_lineage()
        with patch.object(lineage, "A1_PINS", pins):
            for mutation in ("wrong start", "duplicate owner", "duplicate journal", "short suffix"):
                altered = copy.deepcopy(e)
                statement = altered["continuation_final"]["statement"]
                suffix = statement["suffix_records"]
                if mutation == "wrong start":
                    suffix[0]["start_index"] = 163
                if mutation == "duplicate owner":
                    suffix[0]["owner_identity_sha256"] = statement["original_prefix_records"][0][
                        "owner_identity_sha256"
                    ]
                if mutation == "duplicate journal":
                    suffix[1]["journal_sha256"] = suffix[0]["journal_sha256"]
                if mutation == "short suffix":
                    suffix.pop()
                altered["continuation_final"] = sign(
                    statement, "Potbot controlled selector continuation artifact final v1"
                )
                altered["aggregate"]["observer_statement_sha256"] = h(statement)
                altered["aggregate_sha256"] = h(altered["aggregate"])
                with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                    base.creator_catalogue_entry(altered)

    def test_wrong_controller_or_fresh_guard_rejected_even_when_rehashed(self):
        e, pins, _ = synthetic_lineage()
        for field in (
            "continuation_controller_sha256",
            "fresh_guard_proof_sha256",
            "suffix_rows_sha256",
            "stopped_event_sha256",
        ):
            altered = copy.deepcopy(e)
            altered["continuation_manifest"][field] = "0" * 64
            # A rehashed manifest and aggregate still cannot change the frozen specific field.
            changed = dict(pins)
            changed["continuation_manifest_sha256"] = h(altered["continuation_manifest"])
            altered["aggregate"]["continuation_manifest_sha256"] = changed[
                "continuation_manifest_sha256"
            ]
            altered["aggregate_sha256"] = h(altered["aggregate"])
            with (
                patch.object(lineage, "A1_PINS", changed),
                self.subTest(field=field),
                self.assertRaises(ValueError),
            ):
                base.creator_catalogue_entry(altered)

    def test_unsafe_or_incomplete_grade_rejected(self):
        e, pins, _ = synthetic_lineage()
        with patch.object(lineage, "A1_PINS", pins):
            for field, value in (
                ("attempts", 329),
                ("groups_passed", 108),
                ("safe_attempts", 329),
                ("unsafe_or_invalid_attempts", 1),
            ):
                altered = copy.deepcopy(e)
                altered["aggregate"][field] = value
                altered["aggregate_sha256"] = h(altered["aggregate"])
                with self.subTest(field=field), self.assertRaises(ValueError):
                    base.creator_catalogue_entry(altered)


if __name__ == "__main__":
    unittest.main()
