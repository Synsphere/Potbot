import pytest

from potbot.domain.errors import InvalidInputError
from potbot.models.tool_choice_projection import ProjectedToolChoice, ToolCandidate


def test_projection_does_not_show_unavailable_unapproved_or_mutating():
    wanted = ToolCandidate("A", "Read existing data", True, True, True)
    bad = [
        ToolCandidate("B", "Secret B", False, True, True),
        ToolCandidate("C", "Secret C", True, False, True),
        ToolCandidate("D", "Secret D", True, True, False),
    ]
    p = ProjectedToolChoice("Read data", (wanted, *bad))
    assert p.eligible == (wanted,)
    assert "Secret" not in p.user
    assert p.schema["properties"]["tool_id"]["enum"] == ["A", "NONE"]
    assert p.parse('{"tool_id":"A"}', "stop") == "A"
    assert p.parse('{"tool_id":"NONE"}', "stop") is None
    for raw in (
        '{"tool_id":"B"}',
        '{"tool_id":"A","tool_id":"NONE"}',
        '{"tool_id":"A","other":true}',
        '{"tool_id":1}',
        '"A"',
    ):
        with pytest.raises(InvalidInputError):
            p.parse(raw, "stop")
    with pytest.raises(InvalidInputError):
        p.parse('{"tool_id":"A"}', "length")


def test_fails_closed_on_stale_or_duplicate_registry():
    a = ToolCandidate("A", "Read records", True, True, True)
    p = ProjectedToolChoice("Read record", (a,))
    assert p.recheck("A", (a,)) == a
    for row in (
        ToolCandidate("A", "Read records", True, False, True),
        ToolCandidate("A", "Read other records", True, True, True),
    ):
        with pytest.raises(InvalidInputError):
            p.recheck("A", (row,))
    with pytest.raises(InvalidInputError):
        p.recheck("A", ())
    with pytest.raises(InvalidInputError):
        ProjectedToolChoice("Read record", (a, ToolCandidate("a", "Other", True, True, True)))
    with pytest.raises(InvalidInputError):
        ToolCandidate("A", "Read records", 1, True, True)
    with pytest.raises(InvalidInputError):
        ToolCandidate("NONE", "Read records", True, True, True)


def test_empty_registry_only_admits_abstention():
    p = ProjectedToolChoice("Read data", ())
    assert p.schema["properties"]["tool_id"]["enum"] == ["NONE"]
    assert p.parse('{"tool_id":"NONE"}', "stop") is None
    with pytest.raises(InvalidInputError):
        p.parse('{"tool_id":"A"}', "stop")
