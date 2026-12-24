import pytest

from potbot.domain.errors import InvalidInputError
from potbot.models.coding_fix_selection import CodingFixSelection, FixCandidate


def test_selection_never_executes_code_and_only_accepts_supplied_numeric_id():
    candidates = (
        FixCandidate(3, "raise RuntimeError('must never execute')"),
        FixCandidate(1, "return 3"),
    )
    p = CodingFixSelection("select correct implementation", candidates)
    assert p.schema["properties"]["answer"]["enum"] == [1, 3]
    assert "must never execute" in p.user
    assert p.parse('{"answer":1}', "stop") == 1
    for raw in (
        '{"answer":0}',
        '{"answer":true}',
        '{"answer":1,"answer":3}',
        '{"answer":1,"extra":2}',
    ):
        with pytest.raises(InvalidInputError):
            p.parse(raw, "stop")
    with pytest.raises(InvalidInputError):
        p.parse('{"answer":1}', "length")


def test_candidate_ids_are_unique_and_strictly_typed():
    a = FixCandidate(1, "return 1")
    with pytest.raises(InvalidInputError):
        CodingFixSelection("spec", (a, a))
    with pytest.raises(InvalidInputError):
        FixCandidate(True, "return 1")
