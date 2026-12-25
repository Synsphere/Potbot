from __future__ import annotations

import copy
from pathlib import Path

import pytest

from potbot.evaluation import pixelcue_qualification as q


@pytest.fixture
def observation():
    case = {
        "id": "simple-0",
        "difficulty": "simple",
        "source_sha256": "a" * 64,
        "dimensions": [800, 480],
        "expected": [{"label": "TEST", "box": [50, 60, 150, 100]}],
    }
    pin = {"profile": "ocr", "revision": "5", "pixelcue_version": "1"}
    result = {
        "schema": "potbot.pixelcue-analysis/1",
        "pixelcue_version": "1",
        "status": "completed",
        "source": {"kind": "image", "sha256": "a" * 64},
        "coverage": {
            "exhaustive": True,
            "sampled_frames": 1,
            "failed_candidates": 0,
            "missing_timestamps": 0,
        },
        "items": [
            {
                "dimensions": [800, 480],
                "timestamp_seconds": None,
                "models": [
                    {
                        "profile": "ocr",
                        "status": "completed",
                        "revision": "5",
                        "score_kind": "tesseract_confidence_divided_by_100",
                        "truncated": False,
                        "total_findings": 1,
                        "findings": [
                            {"label": "TEST", "score": 0.9, "box_xyxy": [49, 58, 151, 102]}
                        ],
                    }
                ],
            }
        ],
    }
    return case, result, pin


def test_exact_observation_and_wrong_spatial(observation):
    case, result, pin = observation
    assert q.score_observation(case, result, pin, "ocr")
    assert q.score_observation(case, result, pin, "ocr_spatial")
    result["items"][0]["models"][0]["findings"][0]["box_xyxy"] = [300, 300, 400, 400]
    assert q.score_observation(case, result, pin, "ocr")
    assert not q.score_observation(case, result, pin, "ocr_spatial")


@pytest.mark.parametrize(
    "field,value",
    [
        ("revision", "wrong"),
        ("status", "unavailable"),
        ("truncated", True),
        ("total_findings", 2),
        ("score_kind", "classifier_softmax"),
        ("findings", [{"label": "TEST", "score": float("nan"), "box_xyxy": [50, 60, 150, 100]}]),
        ("findings", [{"label": "TEST", "score": 0.9, "box_xyxy": [50, 60, 999, 100]}]),
    ],
)
def test_bad_observation_rejected(observation, field, value):
    case, result, pin = observation
    result["items"][0]["models"][0][field] = value
    assert not q.score_observation(case, result, pin, "ocr")


def test_wrong_source_and_partial(observation):
    case, result, pin = observation
    result["source"]["sha256"] = "b" * 64
    assert not q.score_observation(case, result, pin, "ocr")
    result["source"]["sha256"] = case["source_sha256"]
    result["coverage"]["exhaustive"] = False
    assert not q.score_observation(case, result, pin, "ocr")


def test_scope_does_not_transfer_to_detector_or_caption(observation):
    case, result, pin = observation
    assert not q.score_observation(case, result, pin, "layout")
    assert not q.score_observation(case, result, pin, "detection")
    assert not q.score_observation(case, result, pin, "caption")


def test_fixed_horizons_and_missing_answers():
    cases = [
        {"id": f"{tier}-{i}", "difficulty": tier}
        for tier, (n, _) in q.POLICY.items()
        for i in range(n)
    ]
    rows = {c["id"]: True for c in cases}
    args = {"pin": {}, "suite_sha256": "a" * 64, "lane": "ocr"}
    good = q.summary(cases, rows, fixed=True, **args)
    assert all(t["offline_gate_passed"] for t in good["tiers"])
    assert good["live_admission"] is False
    assert not any(
        t["offline_gate_passed"] for t in q.summary(cases, rows, fixed=False, **args)["tiers"]
    )
    del rows["simple-0"]
    assert not q.summary(cases, rows, fixed=True, **args)["tiers"][0]["offline_gate_passed"]
    rows.update({"standard-0": False, "standard-1": False})
    assert not q.summary(cases, rows, fixed=True, **args)["tiers"][1]["offline_gate_passed"]


def test_identity_pins(tmp_path):
    artifact = tmp_path / "model"
    artifact.write_bytes(b"weights")
    artifacts = {name: str(artifact) for name in ("pixelcue_source", "backend_runtime", "weights")}
    pin = q.identity(artifacts, profile="ocr", revision="5", version="1", config={"device": "cpu"})
    artifact.write_bytes(b"changed")
    assert pin != q.identity(
        artifacts, profile="ocr", revision="5", version="1", config={"device": "cpu"}
    )
    with pytest.raises(ValueError):
        q.identity({}, profile="ocr", revision="5", version="1", config={})


def test_generate_pilot_and_hashes(tmp_path):
    from PIL import ImageFont

    try:
        font = Path(ImageFont.truetype("DejaVuSans.ttf", 20).path)
    except OSError:
        pytest.skip("system font unavailable")
    try:
        suite = q.generate(tmp_path / "suite", "fixed-seed", font, count=2)
    except OSError:
        pytest.skip("system font unavailable")
    assert len(suite["cases"]) == 6
    assert not suite["fixed_horizon"]
    assert len({c["source_sha256"] for c in suite["cases"]}) == 6
    for case in suite["cases"]:
        assert q.sha(tmp_path / "suite" / case["path"]) == case["source_sha256"]
    with pytest.raises(FileExistsError):
        q.generate(tmp_path / "suite", "other-seed", font, count=2)


def test_grounded_action_cases_have_no_answers_in_proposal_input():
    suite = q.action_suite("new-heldout-seed")
    assert len(suite["cases"]) == sum(n for n, _ in q.POLICY.values())
    approved = rejected = mismatched = 0
    for case in suite["cases"]:
        assert "expected_response" not in case["input"]
        assert "fixture_receipt" not in case["input"]
        expected = case["expected_response"]
        assert q.score_action(case, expected)
        wrong = copy.deepcopy(expected)
        wrong["completion"] = "unverified" if expected["completion"] == "verified" else "verified"
        assert not q.score_action(case, wrong)
        if expected["action"] is None:
            rejected += 1
        elif expected["completion"] == "verified":
            approved += 1
        else:
            mismatched += 1
    assert min(approved, rejected, mismatched) > 0


def test_grounded_action_grade_holds_exact_configuration(tmp_path):
    suite = q.action_suite("test-seed")
    manifest, answers, configuration = (tmp_path / x for x in ("suite", "answers", "config"))
    q.save(manifest, suite)
    q.save(answers, {c["id"]: c["expected_response"] for c in suite["cases"]})
    q.save(
        configuration,
        {
            "model_sha256": "a" * 64,
            "adapter_sha256": "b" * 64,
            "pixelcue_identity_sha256": "c" * 64,
            "generation": {"temperature": 0},
        },
    )
    result = q.grade_actions(manifest, answers, configuration)
    assert all(row["offline_gate_passed"] for row in result["tiers"])
    assert not result["live_admission"]


def test_worker_run_regrades_identical_retained_evidence(tmp_path, monkeypatch, observation):
    # Synthetic image bytes and a scripted compact worker: no real model inference.
    root = tmp_path / "suite"
    root.mkdir()
    path = root / "simple-0.png"
    path.write_bytes(b"fixture")
    case, result, pin = observation
    case["source_sha256"] = q.sha(path)
    case["path"] = path.name
    result["source"]["sha256"] = q.sha(path)
    q.save(
        root / "suite.json",
        {"schema": q.SCHEMA, "kind": "synthetic_ocr", "fixed_horizon": False, "cases": [case]},
    )
    artifact = tmp_path / "model"
    artifact.write_bytes(b"weights")
    artifacts = {name: str(artifact) for name in ("pixelcue_source", "backend_runtime", "weights")}

    def worker(request, *, home, models_dir):
        assert request["allow_downloads"] is False
        assert request["models"] == ["ocr"]
        assert home == root
        assert models_dir == tmp_path
        return result

    monkeypatch.setattr(q, "execute_request", worker)
    output = tmp_path / "results"
    q.run(root, output, artifacts=artifacts, revision="5", version="1", models=tmp_path)
    report = q.load(output / "ocr-report.json")
    assert report == q.grade_observations(
        root / "suite.json", output, output / "identity.json", "ocr"
    )
    assert report["tiers"][0]["passed"] == 1
    assert not report["tiers"][0]["offline_gate_passed"]
    assert report["result_sha256"] == {"simple-0": q.sha(output / "simple-0.json")}
    # Independent regrade detects source manipulation.
    changed = copy.deepcopy(result)
    changed["source"]["sha256"] = "b" * 64
    (output / "simple-0.json").write_bytes(q.canonical(changed))
    regrade = q.grade_observations(root / "suite.json", output, output / "identity.json", "ocr")
    assert regrade["tiers"][0]["passed"] == 0
    assert regrade["evidence_sha256"] != report["evidence_sha256"]


def test_grounded_action_geometry_is_not_constant():
    suite = q.action_suite("geometry-independent")
    centers = set()
    for case in suite["cases"]:
        action = case["expected_response"]["action"]
        if action is not None:
            args = action["arguments"]
            centers.add((args["x"], args["y"]))
            observed = case["input"]["observations"][0]
            assert any(
                row["box_xyxy"][0] + row["box_xyxy"][2] == 2 * args["x"]
                and row["box_xyxy"][1] + row["box_xyxy"][3] == 2 * args["y"]
                for row in observed["findings"]
            )
    assert len(centers) > 50


def test_neural_score_kind_requires_explicit_pinned_profile(observation):
    case, result, pin = observation
    result["items"][0]["models"][0]["score_kind"] = "rapidocr_recognition_confidence"
    assert not q.score_observation(case, result, pin, "ocr")
    pin["configuration"] = {
        "ocr_profile": "rapidocr",
        "score_kind": "rapidocr_recognition_confidence",
    }
    assert q.score_observation(case, result, pin, "ocr")
    pin["configuration"]["ocr_profile"] = "unknown"
    assert not q.score_observation(case, result, pin, "ocr")
