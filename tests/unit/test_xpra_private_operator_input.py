"""No production credentials: private input is a direct, redacted host pipe."""

import asyncio
from types import SimpleNamespace

import pytest

from potbot.tools.xpra_browser_worker import (
    HOST_PRIVATE_INPUT,
    BrowserWorker,
    browser_operation_may_mutate,
    validate_command,
)


def command(event=None):
    return {
        "op": HOST_PRIVATE_INPUT,
        "origin": "https://login.example.com",
        "event": event or {"kind": "text", "text": "fixture-only"},
    }


def test_only_private_input_validator_admits_operator_event():
    c = command()
    for kwargs in ({}, {"allow_login": True}):
        with pytest.raises(ValueError):
            validate_command(c, **kwargs)
    assert validate_command(c, allow_private_input=True) == c
    assert browser_operation_may_mutate(c)
    for bad in (
        {"kind": "key", "key": "Control+L"},
        {"kind": "text", "text": "fixture\n"},
        {"kind": "click", "x": 3, "y": 4, "button": "right"},
        {"kind": "text", "text": "a" * 129},
    ):
        with pytest.raises(ValueError):
            validate_command(command(bad), allow_private_input=True)


def test_worker_redacts_input_and_rejects_wrong_origin_or_frame():
    events = []

    async def evaluate(*_):
        return page.allowed

    async def text(value):
        events.append(value)

    page = SimpleNamespace(
        url="https://login.example.com/form",
        allowed=True,
        evaluate=evaluate,
        keyboard=SimpleNamespace(insert_text=text),
    )
    worker = object.__new__(BrowserWorker)
    worker.page = page
    worker._picker = False
    worker.capture_fenced = False
    result = asyncio.run(worker.execute(command(), allow_private_input=True))
    assert result == {"status": "sent"} and events == ["fixture-only"]
    page.allowed = False
    with pytest.raises(ValueError):
        asyncio.run(worker.execute(command(), allow_private_input=True))
    page.allowed = True
    page.url = "https://different.example.com/"
    with pytest.raises(ValueError):
        asyncio.run(worker.execute(command(), allow_private_input=True))
    assert len(events) == 1
