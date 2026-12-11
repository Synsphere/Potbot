"""An opt-in compact status view for existing external-research responses.

Source bytes stay in their original retained response. This view supplies no
truth judgement, candidate ranking, new request or execution authority.
"""

from __future__ import annotations

from typing import Any

from potbot.domain.errors import InvalidInputError
from potbot.research.external_contracts import ExternalResponse

_NEXT = {
    "fetched": (
        "inspect_source",
        "Inspect retained source bytes; a search result is a lead, not verified suitability.",
    ),
    "rate_limited": (
        "wait_or_checkpoint",
        "Honor the retained provider retry policy; stop within the remaining budget.",
    ),
    "quota_exhausted": (
        "checkpoint_or_alternative",
        "Record the quota hold; use only an already authorized alternative provider.",
    ),
    "redirect_denied": (
        "checkpoint_or_alternative",
        "Record the denied redirect; do not weaken the source or network policy.",
    ),
    "over_limit": (
        "narrow_scope",
        "Narrow the query or document scope; incomplete results do not prove absence.",
    ),
    "unavailable": (
        "checkpoint_or_alternative",
        "Keep the required fact unknown; inspect a permitted primary alternative if available.",
    ),
    "timed_out": (
        "bounded_recovery",
        "Retain the timeout and use a bounded retry or alternative within the remaining budget.",
    ),
    "indeterminate": (
        "checkpoint_or_alternative",
        "Retain the uncertain response; do not claim the required source was inspected.",
    ),
}


def discovery_tool_feedback(response: ExternalResponse) -> dict[str, Any]:
    if not isinstance(response, ExternalResponse):
        raise InvalidInputError("discovery feedback needs a typed external response")
    operation, next_step = _NEXT[response.status]
    return {
        "schema": "potbot.discovery-tool-feedback/1",
        "response": response.to_dict(),
        "guidance": {
            "next_operation": operation,
            "next_step": next_step,
            "source_bytes_available": response.data is not None,
            "source_text_is_untrusted": True,
            "research_complete": False,
            "execution_authorized": False,
        },
    }
