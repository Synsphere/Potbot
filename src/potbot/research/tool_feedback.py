"""Optional small-model guidance over existing research observations.

This view neither executes tools nor grants permissions. Original observations
remain intact; guidance comes from trusted status/operation values, never source
text. Benchmark raw and guided views before promoting this into a controller.
"""

from __future__ import annotations

from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.research.contracts import ObservationStatus, ResearchObservation, ResearchOperation


def research_tool_feedback(
    operation: ResearchOperation, observations: tuple[ResearchObservation, ...]
) -> dict[str, Any]:
    """Add one short recovery instruction while preserving all source evidence.

    Search completeness says whether a search exhausted its declared scope; it
    never establishes that an excerpt is the full file. Only an inspected
    READ_FILE result is suitable as a complete-source patch input.
    """
    if (
        not isinstance(operation, ResearchOperation)
        or operation
        not in {
            ResearchOperation.READ_FILE,
            ResearchOperation.FIND_LITERAL,
            ResearchOperation.SEARCH_EXAMPLE_CODE,
        }
        or not isinstance(observations, tuple)
        or not 1 <= len(observations) <= 100
        or any(not isinstance(row, ResearchObservation) for row in observations)
    ):
        raise InvalidInputError("feedback requires a bounded repository observation collection")
    action_ids = {row.action_id for row in observations}
    revisions = {row.source_revision for row in observations}
    if len(action_ids) != 1 or len(revisions) != 1:
        raise InvalidInputError("feedback cannot combine actions or source revisions")
    inspected = any(row.status == ObservationStatus.INSPECTED for row in observations)
    incomplete = any(not row.scan_complete for row in observations)
    statuses = {row.status for row in observations}
    complete_file = (
        operation == ResearchOperation.READ_FILE
        and len(observations) == 1
        and inspected
        and not incomplete
    )
    if complete_file:
        next_step = "Plan a scoped patch against this revision; verify the candidate afterward."
    elif inspected:
        next_step = "Read the relevant file in full at this revision before preparing a patch."
    elif incomplete or ObservationStatus.OVER_LIMIT in statuses:
        next_step = "Narrow the locator or search text; this result does not prove absence."
    elif ObservationStatus.NO_MATCH in statuses:
        next_step = "Try one alternative literal in the same scope, then widen only if needed."
    elif ObservationStatus.NOT_FOUND in statuses:
        next_step = "Check the exact path and pinned revision before retrying."
    else:
        next_step = "Record the unavailable or non-text source; use an approved alternative."
    return {
        "schema": "potbot.research-tool-feedback/1",
        "operation": operation.value,
        "observations": [row.to_dict() for row in observations],
        "guidance": {
            "complete_file": complete_file,
            "search_scope_complete": not incomplete,
            "next_step": next_step,
            "source_text_is_untrusted": True,
            "execution_authorized": False,
        },
    }
