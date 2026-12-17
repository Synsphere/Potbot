"""Bind parsed native provider calls to Potbot's controller-owned tool authority."""

from __future__ import annotations

from collections.abc import Iterator

from flowproviders.tool_stream import (
    MAX_STREAM as MAX_STREAM,
)
from flowproviders.tool_stream import (
    Row as Row,
)
from flowproviders.tool_stream import (
    chat as chat,
)
from flowproviders.tool_stream import (
    decode_tool_calls,
)
from flowproviders.tool_stream import (
    gemini as gemini,
)
from flowproviders.tool_stream import (
    index as index,
)
from flowproviders.tool_stream import (
    messages as messages,
)
from flowproviders.tool_stream import (
    name as name,
)
from flowproviders.tool_stream import (
    require as require,
)
from flowproviders.tool_stream import (
    responses as responses,
)

from potbot.domain.coding_actions import admit
from potbot.domain.errors import ScopeDeniedError
from potbot.domain.model_proposals import ControllerIdentity
from potbot.domain.serialization import content_hash
from potbot.models.providers.contracts import ProviderAPIError, ProviderSelection, ProviderUsage


def decode(
    selection: ProviderSelection,
    chunks: Iterator[bytes],
    identity: ControllerIdentity,
    allowed: tuple[str, ...],
) -> tuple[list[Row], ProviderUsage]:
    rows, usage = decode_tool_calls(selection, chunks)
    try:
        actions = []
        for row in rows:
            row["local"] = "n_" + content_hash([identity.to_dict(), row["id"]])[:32]
            actions.append(dict(row["args"], id=row["local"], tool=row["name"]))
        admit({"actions": actions}, identity, allowed)
        return rows, usage
    except (
        ScopeDeniedError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        UnicodeError,
        RecursionError,
    ):
        raise ProviderAPIError("invalid_native_call_stream", dispatched=True) from None
