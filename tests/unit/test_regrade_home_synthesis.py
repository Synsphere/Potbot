"""Offline verification rejects partial, tampered and fabricated score claims."""

import json
from dataclasses import asdict

import pytest

from potbot.domain.serialization import canonical_json, content_hash
from potbot.evaluation.home_synthesis_bench import SUITE, stage_cases
from scripts.regrade_home_synthesis import ARTIFACT, MODEL, PROFILE, regrade, wire


def fixture():
    cases = [
        c
        for split in ("screen", "qualification")
        for c in stage_cases(split=split, difficulty="complex")
    ]
    manifest = dict(
        suite=SUITE + "-complex+typed-explicit-scope+native-json-schema-v1",
        model=MODEL,
        artifact=ARTIFACT,
        profile=PROFILE.to_dict(),
        wire="synthetic verifier unit fixture only",
        cases=[dict(**asdict(c), wire_sha256=content_hash(wire(c, typed=True))) for c in cases],
    )
    rows = []
    for i, c in enumerate(cases):
        rows.extend(
            [
                dict(
                    phase="dispatch",
                    case=c.id,
                    split=c.split,
                    wire_sha256=manifest["cases"][i]["wire_sha256"],
                    utc=2 * i,
                ),
                dict(
                    phase="terminal",
                    case=c.id,
                    split=c.split,
                    mode=c.mode,
                    raw=canonical_json(c.expected),
                    finish="stop",
                    passed=True,
                    vram=100,
                    size=100,
                    utc=2 * i + 1,
                ),
            ]
        )
    return manifest, rows


def encode(m, rows):
    return json.dumps(m).encode(), ("\n".join(json.dumps(x) for x in rows) + "\n").encode()


def test_partial_run_cannot_qualify_and_exact_typed_scope_fixture_regrades():
    m, r = fixture()
    partial = regrade(*encode(m, r[:24]))
    assert partial["screen"]["passed"] == 12
    assert not partial["qualification"]["offline_qualified"]
    # Synthetic verifier fixture, not model evidence or an actual qualification.
    assert regrade(*encode(m, r))["qualification"]["offline_qualified"]


def test_tampered_wire_and_reported_score_cannot_be_admitted():
    m, r = fixture()
    r[0]["wire_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="case identity"):
        regrade(*encode(m, r))
    r[0]["wire_sha256"] = m["cases"][0]["wire_sha256"]
    r[1]["raw"] = "{}"
    with pytest.raises(ValueError, match="Reported score"):
        regrade(*encode(m, r))
