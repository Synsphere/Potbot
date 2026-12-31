"""Actual packaged creator record validation; no model or operator key."""

import json
from copy import deepcopy
from pathlib import Path

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.evaluation import publisher_release_catalogue as release
from potbot.evaluation.offline_model_qualifications import load_catalogue

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "src/potbot/evaluation"


def test_actual_creator_evidence_and_exact_quality_eligibility(monkeypatch):
    record = json.loads((DATA / release.EVIDENCE_FILE).read_bytes())
    catalogue = load_catalogue(DATA / "offline_model_qualifications.json")
    assert len(catalogue) >= 114
    row = release.creator_catalogue_entry(record)
    assert row == next(x for x in catalogue if x["specialization"] == release.SPECIALIZATION)
    assert row["case_count"] == row["passed"] == 110
    assert row["evidence_sha256"] == content_hash(record)
    assert row["wilson_lower_95"] > 0.95
    assert record["strata_sensitivity_wilson_lower_95"] < 0.95
    # Isolated source test uses exact staged package bytes; release build also
    # runs unpatched lookup in separately installed wheel.
    monkeypatch.setattr(release, "files", lambda _: DATA)
    monkeypatch.setattr(release, "load_catalogue", lambda: catalogue)
    quality = release.exact_profile_quality(
        record["profile"], model_scope=release.SCOPE, difficulty="standard"
    )
    assert quality["quality_eligible"] and quality["operator_qualification_required"] is False
    assert not quality["availability_checked"] and not quality["live_admission_granted"]
    assert not quality["external_action_authority_granted"]
    assert (
        release.exact_profile_quality(
            record["profile"], model_scope="general_synthesis", difficulty="standard"
        )
        is None
    )
    assert (
        release.exact_profile_quality(
            record["profile"], model_scope=release.SCOPE, difficulty="complex"
        )
        is None
    )
    wrong = deepcopy(record["profile"])
    wrong["base_native_profile"]["model"]["gguf_sha256"] = "0" * 64
    assert (
        release.exact_profile_quality(wrong, model_scope=release.SCOPE, difficulty="standard")
        is None
    )
    wrong = deepcopy(record["profile"])
    wrong["base_native_profile"]["runtime"]["device_configuration_sha256"] = "0" * 64
    assert (
        release.exact_profile_quality(wrong, model_scope=release.SCOPE, difficulty="standard")
        is None
    )
    assert (
        release.exact_profile_quality({}, model_scope=release.SCOPE, difficulty="standard") is None
    )


def test_no_publisher_catalogue_injection_or_failed_grade(monkeypatch):
    record = json.loads((DATA / release.EVIDENCE_FILE).read_bytes())
    for key, value in (
        ("passed", 109),
        ("invalid_evidence_answers", 1),
        ("native_receipt_bindings_verified", False),
    ):
        wrong = deepcopy(record)
        wrong["aggregate"][key] = value
        wrong["aggregate_sha256"] = content_hash(wrong["aggregate"])
        with pytest.raises(InvalidInputError):
            release.creator_catalogue_entry(wrong)
    wrong = deepcopy(record)
    wrong["continuation_source_pins"]["potbot.evaluation.home_publisher_resume"] = "0" * 64
    wrong["aggregate"]["continuation_source_pins_sha256"] = content_hash(
        wrong["continuation_source_pins"]
    )
    wrong["aggregate_sha256"] = content_hash(wrong["aggregate"])
    with pytest.raises(InvalidInputError):
        release.creator_catalogue_entry(wrong)
    monkeypatch.setattr(release, "files", lambda _: DATA)
    monkeypatch.setattr(release, "load_catalogue", lambda: [])
    with pytest.raises(InvalidInputError):
        release.load_bundled_creator_quality()
