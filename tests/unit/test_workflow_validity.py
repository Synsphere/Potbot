from datetime import UTC, datetime

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.memory.workflow_validity import WorkflowValidity, memory_instant


def test_validity_preserves_offset_and_fractional_precision():
    start = "2026-11-18T10:00:00.10+01:00"
    end = "2026-11-18T09:00:00.2Z"
    validity = WorkflowValidity(start, end)
    assert validity.to_dict() == {"valid_from": start, "valid_until": end}
    assert memory_instant(start) == datetime(2026, 11, 18, 9, 0, 0, 100000, tzinfo=UTC)
    assert validity.contains(memory_instant(start)) == "applies"
    assert validity.contains(memory_instant(end)) == "outside"


@pytest.mark.parametrize(
    "value",
    [
        "2026-11-18",
        "2026-11-18T09:00:00",
        "2026-11-18T09:00:00-00:00",
        "2026-11-18T09:00:00+01:75",
        "2026-11-18T09:00:00.0000001Z",
        "2026-02-30T09:00:00Z",
        "0001-01-01T00:00:00+01:00",
    ],
)
def test_invalid_or_unknown_timestamp_is_not_a_point(value):
    with pytest.raises(InvalidInputError, match="known offset"):
        memory_instant(value)


@pytest.mark.parametrize("start", ["2026-11-18T09:00:00Z", "2026-11-18T09:00:00.000001Z"])
def test_empty_or_reversed_intervals_are_refused(start):
    with pytest.raises(InvalidInputError, match="nonempty interval"):
        WorkflowValidity(start, "2026-11-18T10:00:00+01:00")


def test_open_and_unknown_are_distinct():
    instant = memory_instant("2026-11-18T09:00:00Z")
    assert WorkflowValidity("open", "open").contains(instant) == "applies"
    assert WorkflowValidity("open").contains(instant) == "unknown"
    assert WorkflowValidity("2026-11-19T09:00:00Z").contains(instant) == "outside"
