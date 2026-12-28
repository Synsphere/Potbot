"""Fabricated unit-test evidence only; never human or model validation."""

import base64
import json
from copy import deepcopy
from dataclasses import asdict
from datetime import UTC, datetime

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.agentic_model_bench import Generation, ModelTarget
from potbot.evaluation.paraphrase_probes import ParaphraseCase
from potbot.evaluation.semantic_formal_qualification import (
    HOLDOUT,
    TRUST,
    blind_packet,
    evaluate,
    signed_message,
    validated_holdout,
)
from potbot.evaluation.semantic_formal_run import grader_sha256, run_formal
from potbot.evaluation.semantic_probes import DIVERSITY, ENTAILMENT, RELATIONS, EntailmentCase
from potbot.security.public import public_identity_descriptor

FROZEN = "2026-12-28T00:00:00+00:00"
DONE = "2026-12-28T01:00:00+00:00"
NOW = datetime(2026, 12, 28, 2, tzinfo=UTC)


def signer(key, name):
    return {
        "id": name,
        "signer_sha256": public_identity_descriptor(key.public_key().public_bytes_raw())[
            "signer_hash"
        ],
    }


def signed(key, statement):
    return {
        "statement": statement,
        "proof": {
            "identity": public_identity_descriptor(key.public_key().public_bytes_raw()),
            "signature": base64.b64encode(key.sign(signed_message(statement).encode())).decode(),
        },
    }


def make_fixture(generation=False):
    keys = {
        n: Ed25519PrivateKey.generate()
        for n in ("author", "gold_reviewer", "run_observer", "review-a", "review-b")
    }
    suite, mode, unit = (
        (DIVERSITY, "generation", "clause") if generation else (ENTAILMENT, "entailment", None)
    )
    target = ModelTarget(
        "synthetic-target",
        "synthetic-fixture",
        "loopback_openai",
        ("synthesis",),
        "fixture-revision",
        base_url="http://127.0.0.1:8123/v1",
        max_output_tokens=128,
    )
    scope = dict(
        suite=suite,
        mode=mode,
        tier="complex",
        unit=unit,
        target=json.loads(canonical_json(asdict(target))),
        profile="raw-v1",
        model_configuration_sha256="a" * 64,
        runtime_sha256="b" * 64,
        transport_sha256="c" * 64,
        sampling_sha256=content_hash({}),
        grader_sha256=grader_sha256(),
    )
    rows = []
    answers = {}
    for i in range(53):
        source = f"Fixture witness {i} repaired a blue clock."
        if generation:
            for j in range(3):
                cid = f"fixture-{i}-{j}"
                case = ParaphraseCase(
                    cid, "generation", "fixture", source, (), (), f"Rewrite {source}, strategy {j}"
                )
                rows.append(
                    dict(
                        id=cid,
                        family=f"test-family-{i}",
                        source_group=f"test-group-{i}",
                        reference=json.loads(canonical_json(asdict(case))),
                    )
                )
                answers[cid] = json.dumps(
                    {
                        "paraphrase": [
                            f"Witness {i} fixed the clock that was blue.",
                            f"The blue clock was mended by fixture witness {i}.",
                            f"A blue timepiece was repaired by fixture witness {i}.",
                        ][j]
                    }
                )
        else:
            cid = f"fixture-{i}"
            relation = RELATIONS[i % 5]
            case = EntailmentCase(
                cid, "fixture", source, f"Fixture candidate {i}.", relation, f"Compare fixture {i}."
            )
            rows.append(
                dict(
                    id=cid,
                    family=f"test-family-{i}",
                    source_group=f"test-group-{i}",
                    reference=asdict(case),
                )
            )
            answers[cid] = json.dumps({"relation": relation})
    controls = (
        [
            dict(
                id=f"control-{i}",
                family=f"control-family-{i}",
                source=f"Control {i} input",
                candidate=f"Control {i} candidate",
                relation=RELATIONS[i % 5],
                fluent=i % 2 == 0,
            )
            for i in range(50)
        ]
        if generation
        else []
    )
    holdout = dict(
        schema=HOLDOUT,
        evidence_kind="synthetic_test",
        suite=suite,
        mode=mode,
        tier="complex",
        unit=unit,
        development={
            "manifest_sha256": "e" * 64,
            "families": ["development-1"],
            "source_sha256": ["d" * 64],
        },
        cases=rows,
        review_controls=controls,
    )
    criteria = {
        "minimum_class_groups": 10,
        "maximum_class_imbalance": 2,
        "minimum_class_accuracy_bps": 9000,
        "review_control_groups_per_class": 10 if generation else None,
        "review_control_accuracy_bps": 9000 if generation else None,
        "diversity": {
            "attempts_per_source": 3,
            "minimum_distinct": 2,
            "minimum_mean_source_edit_bps": 2000,
        }
        if generation
        else None,
    }
    trust = dict(
        schema=TRUST,
        evidence_kind="synthetic_test",
        scope=scope,
        criteria=criteria,
        holdout_sha256=content_hash(holdout),
        frozen_at=FROZEN,
        **{n: signer(keys[n], n) for n in ("author", "gold_reviewer", "run_observer")},
        output_reviewers=[signer(keys[n], n) for n in ("review-a", "review-b")]
        if generation
        else [],
    )
    return keys, trust, holdout, answers


def authors(keys, trust, holdout):
    return [
        signed(
            keys[actor],
            dict(
                kind=actor,
                trust_sha256=content_hash(trust),
                holdout_sha256=content_hash(holdout),
                frozen_at=FROZEN,
                evidence_kind=trust["evidence_kind"],
                attests_independent_gold_and_disjoint_families=True,
                attests_no_candidate_results_seen=True,
            ),
        )
        for actor in ("author", "gold_reviewer")
    ]


def evidence(fixture, tmp_path, *, wrong=(), limit=None):
    keys, trust, holdout, answers = fixture
    a, g = authors(keys, trust, holdout)
    _, _, target, cases, _ = validated_holdout(trust, holdout, a, g)
    by_prompt = {c.prompt: cid for cid, c in cases.items()}

    def fake(_target, packet):
        cid = next(cid for prompt, cid in by_prompt.items() if prompt in packet.user)
        reply = answers[cid] if cid not in wrong else '{"relation":"uncertain"}'
        return Generation(reply, 1, 1, 1, returned_model=target.model, finish_reason="stop")

    report = run_formal(
        trust,
        holdout,
        a,
        g,
        tmp_path,
        fake,
        confirm_inference=True,
        can_start=lambda: True,
        max_new_cases=limit,
    )
    manifest = json.loads((tmp_path / "manifest.json").read_text("utf-8"))
    journal = [
        json.loads(line) for line in (tmp_path / "journal.jsonl").read_text("utf-8").splitlines()
    ]
    return a, g, manifest, report, journal


def observe(keys, trust, manifest, report, journal):
    return signed(
        keys["run_observer"],
        dict(
            kind="run_observer",
            trust_sha256=content_hash(trust),
            manifest_sha256=content_hash(manifest),
            report_sha256=content_hash(report),
            journal_sha256=content_hash(journal),
            completed_at=DONE,
            attests_exact_runtime_transport_model_and_no_replay=True,
        ),
    )


def run_result(fixture, e, reviews=()):
    keys, trust, holdout, _ = fixture
    a, g, m, r, j = e
    return evaluate(trust, holdout, a, g, m, r, j, observe(keys, trust, m, r, j), reviews, now=NOW)


def test_closed_synthetic_pass_and_no_real_receipt(tmp_path):
    f = make_fixture()
    result = run_result(f, evidence(f, tmp_path))
    assert result["would_pass"] and result["passed_groups"] == 53
    assert result["quality_evidence"] is None
    assert not result["production_qualified"] and not result["dispatch_granted"]


def test_missing_and_wrong_are_conservative(tmp_path):
    f = make_fixture()
    result = run_result(f, evidence(f, tmp_path, wrong=("fixture-0", "fixture-5"), limit=50))
    assert not result["would_pass"] and result["passed_groups"] == 48


def test_duplicate_journal_and_forged_report_rejected(tmp_path):
    f = make_fixture()
    a, g, m, r, j = evidence(f, tmp_path)
    with pytest.raises(InvalidInputError):
        run_result(f, (a, g, m, r, j + [j[0]]))
    r = deepcopy(r)
    r["grades"][0]["adapted"] = '{"relation":"neither"}'
    with pytest.raises((ValueError, InvalidInputError)):
        run_result(f, (a, g, m, r, j))


def test_family_leakage_and_fewer_independent_groups_fail():
    keys, t, h, _ = make_fixture()
    h["cases"][1]["family"] = h["cases"][0]["family"]
    t["holdout_sha256"] = content_hash(h)
    with pytest.raises(InvalidInputError):
        validated_holdout(t, h, *authors(keys, t, h))
    keys, t, h, _ = make_fixture()
    h["cases"].pop()
    t["holdout_sha256"] = content_hash(h)
    with pytest.raises(InvalidInputError):
        validated_holdout(t, h, *authors(keys, t, h))


def test_two_calibrated_blind_reviews_and_diversity(tmp_path):
    f = make_fixture(True)
    keys, t, h, _ = f
    e = evidence(f, tmp_path)
    a, g, m, r, j = e
    _, _, _, cases, _ = validated_holdout(t, h, a, g)
    packet, private, _, _ = blind_packet(
        h, cases, {x["case_id"]: x["adapted"] for x in r["grades"]}, m["plan_sha256"]
    )
    assert "target" not in packet
    control_fluency = {
        content_hash([x["source"], x["candidate"]]): x["fluent"] for x in h["review_controls"]
    }
    reviews = []
    for reviewer in ("review-a", "review-b"):
        rating = {
            "reviewer_id": reviewer,
            "packet_sha256": content_hash(packet),
            "ratings": [
                {
                    "review_id": item["review_id"],
                    "relation": private["controls"].get(item["review_id"], "equivalent"),
                    "fluent": control_fluency.get(item["review_id"], True),
                }
                for item in packet["items"]
            ],
        }
        reviews.append(
            signed(
                keys[reviewer],
                dict(
                    kind="output_reviewer",
                    trust_sha256=content_hash(t),
                    reviewed_at=DONE,
                    attests_blinded_independent_review=True,
                    rating=rating,
                ),
            )
        )
    result = run_result(f, e, reviews)
    assert result["would_pass"] and result["diversity_gate_passes"]
    assert result["quality_evidence"] is None
    with pytest.raises(InvalidInputError):
        run_result(f, e, reviews[:1])
    broken = deepcopy(reviews[0]["statement"])
    broken["rating"]["ratings"] = [
        x for x in broken["rating"]["ratings"] if x["review_id"] not in private["controls"]
    ]
    result = run_result(f, e, [signed(keys["review-a"], broken), reviews[1]])
    assert not result["would_pass"] and not result["reviewer_calibration_passes"]


def test_narrative_valid_partial_order_and_punctuation_copy():
    from potbot.evaluation.advanced_semantic_probes import OrderCase
    from potbot.evaluation.semantic_formal_qualification import _order_class

    case = OrderCase(
        "order", "fixture", "A precedes B, C unspecified", ("A", "B", "C"), (("A", "B"),), "Order"
    )
    assert _order_class(case) == "multiple"
    assert case.outcome('{"order":"C A B"}') == case.outcome('{"order":"A B C"}') == "correct"
    assert case.outcome('{"order":"B A C"}') == "meaning_changed"
    ref = ParaphraseCase("copy", "generation", "fixture", "A blue clock.", (), (), "Rewrite")
    packet, private, attempts, _ = blind_packet(
        {"review_controls": []},
        {"copy": ref},
        {"copy": '{"paraphrase":"A blue clock!"}'},
        "fixture",
    )
    assert not packet["items"] and attempts["copy"] is None


def test_read_run_rejects_torn_journal_and_duplicate_fields(tmp_path):
    from potbot.evaluation.semantic_formal_qualification import read_run

    for name in ("manifest.json", "report.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    (tmp_path / "journal.jsonl").write_text("{}", encoding="utf-8")
    with pytest.raises(InvalidInputError):
        read_run(tmp_path)
    (tmp_path / "journal.jsonl").write_text('{"x":1,"x":2}\n', encoding="utf-8")
    with pytest.raises(InvalidInputError):
        read_run(tmp_path)
