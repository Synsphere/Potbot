import pytest

from potbot.domain.errors import InvalidInputError
from potbot.models.research_metadata_ranking import ResearchRanking, SourceMetadata


def test_ranking_metadata_preserves_all_records_and_rejects_ineligible_proposals():
    good = SourceMetadata(8, "2026-03-02", True, True)
    bad = SourceMetadata(9, "2026-12-23", True, False)
    p = ResearchRanking("engineering", (bad, good))
    assert p.schema["properties"]["answer"]["enum"] == [8, 9, -1]
    assert '"source_id":9' in p.user
    assert p.parse('{"answer":8}', "stop") == 8
    assert p.parse('{"answer":-1}', "stop") is None
    for raw in (
        '{"answer":9}',
        '{"answer":1}',
        '{"answer":true}',
        '{"answer":8,"answer":-1}',
        '{"answer":8,"extra":2}',
    ):
        with pytest.raises(InvalidInputError):
            p.parse(raw, "stop")
    with pytest.raises(InvalidInputError):
        p.parse('{"answer":8}', "length")


def test_metadata_strictly_typed_dates_and_unique_ids():
    a = SourceMetadata(8, "2026-03-02", True, True)
    with pytest.raises(InvalidInputError):
        ResearchRanking("research", (a, a))
    for args in (
        (8, "not a date", True, True),
        (8, "20260302", True, True),
        (True, "2026-03-02", True, True),
        (8, "2026-03-02", 1, True),
    ):
        with pytest.raises(InvalidInputError):
            SourceMetadata(*args)
