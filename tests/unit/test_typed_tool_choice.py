import json
import zipfile
from pathlib import Path

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.models.typed_tool_choice import SYSTEM, TypedDomainToolChoice, TypedToolCandidate


def row(id, field, *, domain="museum", available=True, approved=True, read_only=True):
    return TypedToolCandidate(id, domain, field, available, approved, read_only)


def choice(*registry):
    return TypedDomainToolChoice(
        "Find the museum's opening time",
        "museum",
        ("opening time", "closing time", "admission charge"),
        registry,
    )


def test_model_sees_ontology_not_tool_metadata():
    p = choice(row("SECRET", "opening time"), row("DENIED", "closing time", approved=False))
    assert json.loads(p.user) == {
        "request": p.request,
        "domain": "museum",
        "field_vocabulary": ["opening time", "closing time", "admission charge"],
    }
    assert "SECRET" not in p.user and "DENIED" not in p.user and "approved" not in p.user
    assert p.schema["properties"]["requested_field"]["enum"] == [
        "opening time",
        "closing time",
        "admission charge",
        "UNKNOWN",
    ]
    assert p.parse('{"requested_field":"opening time"}', "stop") == "SECRET"
    assert p.parse('{"requested_field":"closing time"}', "stop") is None
    assert p.parse('{"requested_field":"admission charge"}', "stop") is None
    assert p.parse('{"requested_field":"UNKNOWN"}', "stop") is None


@pytest.mark.parametrize(
    "raw",
    [
        '{"requested_field":"Opening time"}',
        '{"requested_field":"time"}',
        '{"requested_field":"opening time","requested_field":"UNKNOWN"}',
        '{"requested_field":"opening time","tool_id":"A"}',
        '{"requested_field":7}',
        '"opening time"',
        "x",
    ],
)
def test_invalid_response(raw):
    with pytest.raises(InvalidInputError):
        choice(row("A", "opening time")).parse(raw, "stop")


def test_truncation_and_ambiguity():
    p = choice(row("A", "opening time"), row("B", "opening time"))
    assert p.parse('{"requested_field":"opening time"}', "stop") is None
    with pytest.raises(InvalidInputError):
        p.parse('{"requested_field":"opening time"}', "length")


@pytest.mark.parametrize(
    "candidate",
    [
        row("A", "opening time", available=False),
        row("A", "opening time", approved=False),
        row("A", "opening time", read_only=False),
        row("A", "opening time", domain="other"),
    ],
)
def test_exact_eligible_same_domain_only(candidate):
    assert choice(candidate, row("B", "closing time")).resolve_field("opening time") is None


def test_recheck_detects_new_ambiguity_revocation_and_ontology_change():
    a = row("A", "opening time")
    p = choice(a)
    assert p.recheck("opening time", "A", p.vocabulary, (a,)) == a
    for registry in [
        (a, row("B", "opening time")),
        (row("A", "opening time", approved=False),),
        (row("A", "closing time"),),
        (),
    ]:
        with pytest.raises(InvalidInputError):
            p.recheck("opening time", "A", p.vocabulary, registry)
    with pytest.raises(InvalidInputError):
        p.recheck("opening time", "A", ("opening time",), (a,))


def test_snapshot_validation():
    with pytest.raises(InvalidInputError):
        choice(row("A", "opening time"), row("a", "closing time"))
    for vocab in [("unknown",), ("opening time", "Opening time"), ("", "closing time")]:
        with pytest.raises(InvalidInputError):
            TypedDomainToolChoice("Find field", "museum", vocab, ())
    with pytest.raises(InvalidInputError):
        row("NONE", "opening time")
    with pytest.raises(InvalidInputError):
        row("A", "opening time", available=1)


def test_actual_qualification_request_and_response_parity():
    archive = (
        Path(__file__).resolve().parents[2]
        / "benchmarks/evidence/2026-12-25-typed-tool-selection/evidence.zip"
    )
    root = "run373-nemotron-typed-vocabulary-easy-tool-qualification/"
    with zipfile.ZipFile(archive) as z:
        m = json.loads(z.read(root + "manifest.json"))
        raw_journal = z.read(root + "journal.jsonl").decode("utf8")
    s = m["settings"]
    assert s["system"] == SYSTEM
    rows = [json.loads(line) for line in raw_journal.splitlines() if line.strip()]
    cases = {c["id"]: c for c in m["cases"]}
    sent = {r["case"]: r for r in rows if r["phase"] == "dispatch"}
    count = 0
    for r in rows:
        if r["phase"] != "terminal":
            continue
        c = cases[r["case"]]
        p = TypedDomainToolChoice(
            c["request"],
            c["domain"],
            tuple(c["vocabulary"]),
            tuple(TypedToolCandidate(**x) for x in c["registry"]),
        )
        req = dict(
            model=s["model"],
            messages=[dict(role="system", content=SYSTEM), dict(role="user", content=p.user)],
            stream=False,
            think=s["think"],
            keep_alive=s["keep_alive"],
            format=p.schema,
            options=s["options"],
        )
        assert content_hash(req) == sent[r["case"]]["request_sha256"]
        try:
            field = p.parse_field(r["raw"], r["finish"])
            assert (field == c["expected_field"]) == r["field_correct"]
            answer = p.resolve_field(field) or "NONE"
            assert answer == r["selected"]
            assert (field == c["expected_field"] and answer == c["expected_tool"]) == r["passed"]
        except InvalidInputError:
            assert not r["passed"]
        count += 1
    assert count == 575 and len(sent) == 575 and len(rows) == 1150
