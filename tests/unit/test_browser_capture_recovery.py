"""Private direct-CDP capture regression; test doubles do not qualify Xpra."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from potbot.tools.xpra_browser_worker import BrowserWorker, validate_command

JPEG = b"\xff\xd8" + b"synthetic-evidence" * 20 + b"\xff\xd9"
PARAMS = {
    "format": "jpeg",
    "quality": 48,
    "fromSurface": True,
    "captureBeyondViewport": False,
}


def browser(packet=None, *, error=None):
    worker = BrowserWorker("playwright", False)
    worker.page = SimpleNamespace(
        screenshot=AsyncMock(side_effect=AssertionError("Page.screenshot helper must not run")),
        url="about:blank",
        evaluate=AsyncMock(return_value=None),
    )
    worker.cdp = SimpleNamespace(send=AsyncMock(return_value=packet, side_effect=error))
    worker._aria = AsyncMock(return_value='- button "Sample"')
    return worker


def sample(worker, *, image=True):
    return asyncio.run(worker.execute({"op": "sample", "image": image}))


def test_private_capture_is_one_bounded_view_request_and_exact_bytes():
    worker = browser({"data": base64.b64encode(JPEG).decode("ascii")})
    value = sample(worker)
    frame = value["frame"]
    assert (frame["mime"], frame["bytes"], frame["sha256"]) == (
        "image/jpeg",
        len(JPEG),
        hashlib.sha256(JPEG).hexdigest(),
    )
    assert base64.b64decode(frame["base64"], validate=True) == JPEG
    assert value["aria"] == '- button "Sample"'
    worker.cdp.send.assert_awaited_once_with("Page.captureScreenshot", PARAMS)
    worker.page.screenshot.assert_not_awaited()
    # The trusted internal evidence path must not become public CDP authority.
    with pytest.raises(ValueError):
        validate_command({"op": "cdp", "method": "Page.captureScreenshot"})


@pytest.mark.parametrize("engine", ["playwright", "patchright"])
@pytest.mark.parametrize("stealth", [False, True])
def test_surface_does_not_start_a_stalled_native_view_request(engine, stealth):
    async def scenario():
        worker = browser()
        worker.stealth = stealth
        worker.engine = engine

        async def capture(method, params):
            if not params["fromSurface"]:
                # Reproduce the observed mapped-window first-frame stall.
                await asyncio.Future()
            return {"data": base64.b64encode(JPEG).decode("ascii")}

        worker.cdp.send.side_effect = capture
        async with asyncio.timeout(0.1):
            result = await worker.execute({"op": "sample", "image": True})
        assert base64.b64decode(result["frame"]["base64"], validate=True) == JPEG
        assert result["frame"]["sha256"] == hashlib.sha256(JPEG).hexdigest()
        worker.cdp.send.assert_awaited_once_with(
            "Page.captureScreenshot", {**PARAMS, "fromSurface": True}
        )
        worker.page.screenshot.assert_not_awaited()
        worker.page.evaluate.assert_not_awaited()
        assert not worker.capture_fenced

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", ["playwright", "patchright"])
@pytest.mark.parametrize("stealth", [False, True])
def test_completed_surface_unavailable_tries_native_view_once(engine, stealth):
    worker = browser()
    worker.stealth = stealth
    worker.engine = engine
    engine_error = type("Error", (Exception,), {"__module__": engine + "._impl._errors"})
    worker.cdp.send.side_effect = [
        engine_error(
            "CDPSession.send: Protocol error (Page.captureScreenshot): Unable to capture screenshot"
        ),
        {"data": base64.b64encode(JPEG).decode("ascii")},
    ]
    result = sample(worker)
    assert base64.b64decode(result["frame"]["base64"], validate=True) == JPEG
    assert result["frame"]["sha256"] == hashlib.sha256(JPEG).hexdigest()
    assert [call.args for call in worker.cdp.send.await_args_list] == [
        ("Page.captureScreenshot", PARAMS),
        ("Page.captureScreenshot", {**PARAMS, "fromSurface": False}),
    ]
    worker.page.screenshot.assert_not_awaited()
    worker.page.evaluate.assert_not_awaited()
    assert not worker.capture_fenced


def test_omit_image_has_digest_and_no_encoded_bytes():
    worker = browser({"data": base64.b64encode(JPEG).decode()})
    frame = sample(worker, image=False)["frame"]
    assert frame == {
        "mime": "image/jpeg",
        "sha256": hashlib.sha256(JPEG).hexdigest(),
        "bytes": len(JPEG),
    }
    worker.cdp.send.assert_awaited_once()


@pytest.mark.parametrize(
    "packet",
    [
        {},
        {"data": 7},
        {"data": "$$$"},
        {"data": "A" * 800001},
        {"data": base64.b64encode(b"not-a-jpeg").decode()},
        {"data": base64.b64encode(b"\xff\xd8" + b"a" * 600001 + b"\xff\xd9").decode()},
    ],
)
def test_invalid_capture_fails_closed_without_retry(packet):
    worker = browser(packet)
    with pytest.raises(ValueError, match="render sample"):
        sample(worker)
    worker.cdp.send.assert_awaited_once()
    worker.page.screenshot.assert_not_awaited()


@pytest.mark.parametrize(
    "failure",
    [RuntimeError("browser disconnected"), PermissionError("fixture denial")],
)
def test_capture_errors_propagate_with_no_second_attempt(failure):
    worker = browser(error=failure)
    with pytest.raises(type(failure)):
        sample(worker)
    worker.cdp.send.assert_awaited_once()
    worker.page.screenshot.assert_not_awaited()


def test_capture_timeout_never_overlaps_a_still_pending_native_capture():
    worker = browser()
    worker.cdp.send.side_effect = [TimeoutError(), {"data": base64.b64encode(JPEG).decode()}]
    with pytest.raises(TimeoutError):
        sample(worker)
    worker.cdp.send.assert_awaited_once_with("Page.captureScreenshot", PARAMS)
    worker.page.screenshot.assert_not_awaited()


@pytest.mark.parametrize(
    "later_command",
    [
        {"op": "sample", "image": True},
        {"op": "sample", "image": False},
        {"op": "navigate", "url": "about:blank"},
        {"op": "input.keyboard", "action": "type", "text": "must not replay"},
    ],
)
def test_capture_timeout_fences_subsequent_requests(later_command):
    worker = browser()
    worker.cdp.send.side_effect = [TimeoutError(), {"data": base64.b64encode(JPEG).decode()}]
    worker.page.goto = AsyncMock()
    worker.page.title = AsyncMock(return_value="Synthetic fixture")
    worker.page.keyboard = SimpleNamespace(insert_text=AsyncMock())
    with pytest.raises(TimeoutError):
        sample(worker)
    with pytest.raises(RuntimeError, match="capture is unresolved"):
        asyncio.run(worker.execute(later_command))
    worker.cdp.send.assert_awaited_once_with("Page.captureScreenshot", PARAMS)
    worker.page.goto.assert_not_awaited()
    worker.page.keyboard.insert_text.assert_not_awaited()


def test_direct_concurrent_captures_have_one_native_owner():
    async def scenario():
        worker = browser()
        entered = asyncio.Event()
        release = asyncio.Event()

        async def capture(method, params):
            entered.set()
            await release.wait()
            return {"data": base64.b64encode(JPEG).decode()}

        worker.cdp.send.side_effect = capture
        first = asyncio.create_task(worker.execute({"op": "sample"}))
        await entered.wait()
        try:
            with pytest.raises(RuntimeError, match="capture is already in progress"):
                await worker.execute({"op": "sample"})
            worker.cdp.send.assert_awaited_once_with("Page.captureScreenshot", PARAMS)
        finally:
            release.set()
            await first
        # A completed response releases ownership; refusing a competing call
        # must not poison an otherwise healthy session.
        assert (await worker.execute({"op": "sample"}))["frame"]["bytes"] == len(JPEG)
        assert worker.cdp.send.await_count == 2

    asyncio.run(scenario())


def test_cancellation_fences_even_after_the_native_request_later_completes():
    async def scenario():
        worker = browser()
        entered = asyncio.Event()
        native_done = asyncio.Event()
        native = None

        async def native_capture():
            entered.set()
            await native_done.wait()
            return {"data": base64.b64encode(JPEG).decode()}

        async def send(method, params):
            nonlocal native
            native = asyncio.create_task(native_capture())
            # Model the actual boundary: cancelling the Python wait does not
            # cancel Chromium's independent compositor request.
            return await asyncio.shield(native)

        worker.cdp.send.side_effect = send
        request = asyncio.create_task(worker.execute({"op": "sample"}))
        await entered.wait()
        try:
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request
            assert native is not None and not native.done()
            with pytest.raises(RuntimeError, match="capture is unresolved"):
                await worker.execute({"op": "sample"})
        finally:
            native_done.set()
            if native is not None:
                await native
        # A late native result is not evidence for a fresh request and cannot
        # silently reopen a fenced session.
        with pytest.raises(RuntimeError, match="capture is unresolved"):
            await worker.execute({"op": "sample"})
        worker.cdp.send.assert_awaited_once_with("Page.captureScreenshot", PARAMS)
        await worker.close()
        with pytest.raises(RuntimeError, match="new operator-managed worker"):
            await worker.start()

    asyncio.run(scenario())


def test_completed_protocol_error_does_not_fence_the_next_observation():
    worker = browser()
    worker.cdp.send.side_effect = [
        RuntimeError("completed fixture protocol error"),
        {"data": base64.b64encode(JPEG).decode()},
    ]
    with pytest.raises(RuntimeError, match="completed fixture"):
        sample(worker)
    assert sample(worker)["frame"]["bytes"] == len(JPEG)
    assert worker.cdp.send.await_count == 2


def test_fenced_wire_worker_reports_once_then_awaits_teardown(monkeypatch):
    from potbot.tools import xpra_browser_worker as module

    worker = browser(error=TimeoutError())
    worker.start = AsyncMock()
    worker.startup_phase = "ready"
    worker.close = AsyncMock()
    requests = [
        {"id": 1, "command": {"op": "sample"}},
        {"id": 2, "command": {"op": "sample"}},
    ]
    source = io.BytesIO(b"".join(json.dumps(item).encode() + b"\n" for item in requests))
    output = io.StringIO()
    monkeypatch.setattr(module, "BrowserWorker", lambda *_: worker)
    monkeypatch.setattr(module.sys, "stdin", SimpleNamespace(buffer=source))
    monkeypatch.setattr(module.sys, "stdout", output)
    asyncio.run(module.serve("playwright", False))
    assert [json.loads(line) for line in output.getvalue().splitlines()] == [
        module.startup_receipt("ready"),
        {
            "id": 1,
            "ok": False,
            "error": "browser command was rejected or failed",
            "indeterminate": False,
            "session_fenced": True,
        },
    ]
    assert json.loads(source.readline())["id"] == 2
    worker.cdp.send.assert_awaited_once_with("Page.captureScreenshot", PARAMS)
    worker.close.assert_awaited_once()


@pytest.mark.parametrize(
    ("fallback", "stealth"), [(False, False), (True, False), (False, True), (True, True)]
)
@pytest.mark.parametrize("engine", ["playwright", "patchright"])
def test_real_timeout_is_one_shared_budget_and_cancels_pending_capture(
    monkeypatch, fallback, stealth, engine
):
    from potbot.tools import xpra_browser_worker as module

    worker = browser()
    worker.stealth = stealth
    worker.engine = engine
    preferred = True
    cancelled = []
    budgets = []
    original_timeout = asyncio.timeout
    native_error = type("Error", (Exception,), {"__module__": engine + "._impl._errors"})

    async def stalled(method, params):
        if fallback and params["fromSurface"] == preferred:
            raise native_error(
                "Protocol error (Page.captureScreenshot): Unable to capture screenshot"
            )
        try:
            await asyncio.Future()
        finally:
            cancelled.append(params["fromSurface"])

    def short_timeout(delay):
        budgets.append(delay)
        return original_timeout(0.01)

    worker.cdp.send.side_effect = stalled
    monkeypatch.setattr(module.asyncio, "timeout", short_timeout)
    with pytest.raises(TimeoutError):
        sample(worker)
    assert budgets == [9.0]
    assert cancelled == [preferred != fallback]
    assert worker.cdp.send.await_count == 1 + int(fallback)
    with pytest.raises(RuntimeError, match="capture is unresolved"):
        sample(worker)
    assert worker.cdp.send.await_count == 1 + int(fallback)


def test_invalid_surface_fallback_is_rejected_without_third_attempt():
    worker = browser()
    native_error = type("Error", (Exception,), {"__module__": "playwright._impl._errors"})
    failure = native_error("Protocol error (Page.captureScreenshot): Unable to capture screenshot")
    worker.cdp.send.side_effect = [failure, {"data": "$$$"}]
    with pytest.raises(ValueError, match="render sample"):
        sample(worker)
    assert worker.cdp.send.await_count == 2


@pytest.mark.parametrize("engine", ["playwright", "patchright"])
def test_native_capture_unavailable_uses_the_other_private_capture_path(engine):
    native_error = type("Error", (Exception,), {"__module__": engine + "._impl._errors"})
    failure = native_error(
        "CDPSession.send: Protocol error (Page.captureScreenshot): Unable to capture screenshot"
    )
    worker = browser()
    worker.engine = engine
    worker.cdp.send.side_effect = [failure, {"data": base64.b64encode(JPEG).decode()}]
    assert sample(worker)["frame"]["sha256"] == hashlib.sha256(JPEG).hexdigest()
    assert worker.cdp.send.await_count == 2
    assert worker.cdp.send.await_args_list[1].args[1]["fromSurface"] is False


@pytest.mark.parametrize("stealth", [False, True])
def test_non_engine_error_with_similar_text_is_not_retried(stealth):
    worker = browser(
        error=RuntimeError("Protocol error (Page.captureScreenshot): Unable to capture screenshot")
    )
    worker.stealth = stealth
    with pytest.raises(RuntimeError):
        sample(worker)
    worker.cdp.send.assert_awaited_once_with("Page.captureScreenshot", PARAMS)


def test_cancellation_propagates_without_capture_fallback():
    worker = browser(error=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        sample(worker)
    worker.cdp.send.assert_awaited_once()


def test_capture_does_not_depend_on_page_controlled_animation_or_scripts():
    worker = browser({"data": base64.b64encode(JPEG).decode()})
    worker.page.evaluate.side_effect = AssertionError("document scripts cannot gate capture")
    assert sample(worker)["frame"]["sha256"] == hashlib.sha256(JPEG).hexdigest()
    worker.page.evaluate.assert_not_awaited()
    worker.cdp.send.assert_awaited_once_with("Page.captureScreenshot", PARAMS)
