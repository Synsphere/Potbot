"""Deterministic CDP/ARIA inspector behavior without a live graphical server."""

import asyncio

from potbot.tools.xpra_browser_worker import BrowserWorker, _safe_url


class FakeCDP:
    def __init__(self):
        self.commands = []

    async def send(self, method, params=None):
        self.commands.append((method, params))
        if method == "DOM.pushNodesByBackendIdsToFrontend":
            return {"nodeIds": [12]}
        if method == "DOM.describeNode":
            return {
                "node": {
                    "nodeName": "BUTTON",
                    "attributes": ["id", "save", "aria-label", "Save", "value", "a secret"],
                }
            }
        if method == "Accessibility.getPartialAXTree":
            return {
                "nodes": [
                    {"role": {"value": "button"}, "name": {"value": "Save"}, "ignored": False}
                ]
            }
        if method == "CSS.getMatchedStylesForNode":
            return {
                "matchedCSSRules": [
                    {
                        "rule": {
                            "selectorList": {"text": "button.primary"},
                            "style": {"styleSheetId": "sheet-one", "range": {"startLine": 38}},
                        }
                    }
                ]
            }
        if method == "CSS.getComputedStyleForNode":
            return {
                "computedStyle": [
                    {"name": "display", "value": "flex"},
                    {"name": "color", "value": "rgb(1,2,3)"},
                    {"name": "private-property", "value": "no"},
                ]
            }
        if method == "DOM.getBoxModel":
            return {"model": {"width": 90, "height": 40, "content": [0, 0, 90, 0, 90, 40, 0, 40]}}
        if method == "DOM.resolveNode":
            return {"object": {"objectId": "opaque-id"}}
        if method == "DOMDebugger.getEventListeners":
            return {
                "listeners": [
                    {"type": "click", "scriptId": "41", "lineNumber": 55, "columnNumber": 0}
                ]
            }
        if method == "DOM.getNodeForLocation":
            return {"backendNodeId": 5}
        return {}


def test_inspect_collects_css_events_ax_without_input_value():
    async def run():
        worker = BrowserWorker("playwright", False)
        worker.cdp = FakeCDP()
        worker._sheets["sheet-one"] = {
            "sourceURL": "https://app.example.test/static/ui.css?token=secret",
            "sourceMapURL": "https://app.example.test/ui.css.map",
        }
        result = await worker.inspect(5)
        assert result["tag"] == "BUTTON"
        assert result["attributes"] == {"id": "save", "aria-label": "Save"}
        assert result["accessibility"][0]["name"] == "Save"
        assert result["styles"][0]["source"] == "https://app.example.test/static/ui.css"
        assert result["styles"][0]["sourceMap"].endswith("ui.css.map")
        assert result["styles"][0]["line"] == 38
        assert result["events"][0]["scriptId"] == "41"
        assert result["computed"]["display"] == "flex"
        assert "private-property" not in result["computed"]
        return worker

    asyncio.run(run())


def test_devtools_picker_uses_overlay_and_hit_test():
    async def run():
        worker = BrowserWorker("playwright", False)
        worker.cdp = FakeCDP()
        assert (await worker.execute({"op": "inspect.start"}))["picker"] is True
        worker._selected.append(5)
        selected = await worker.execute({"op": "inspect.poll"})
        assert selected["selected"]["backendNodeId"] == 5
        assert (await worker.execute({"op": "inspect.at", "x": 12, "y": 18}))["selected"][
            "tag"
        ] == "BUTTON"
        assert (await worker.execute({"op": "inspect.stop"}))["picker"] is False
        assert any(k == "Overlay.setInspectMode" for k, _ in worker.cdp.commands)
        assert any(k == "DOM.getNodeForLocation" for k, _ in worker.cdp.commands)

    asyncio.run(run())


def test_url_projection_omits_query_fragment_and_basic_auth():
    assert (
        _safe_url("https://user:pass@app.example.test:8443/page?token=secret#login")
        == "https://app.example.test:8443/page"
    )


def _startup_failure_fixture(monkeypatch, timeout):
    import errno
    import io
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from potbot.tools import xpra_browser_worker as module

    worker = module.BrowserWorker("playwright", False)

    async def broken():
        worker.startup_phase = "cdp_session"
        if timeout:
            await asyncio.sleep(10)
        else:
            raise OSError(errno.EIO, "private path and CONNECT token")

    worker.start = broken
    worker.close = AsyncMock()
    source = io.BytesIO(b'{"id":1,"command":{"op":"state"}}\n')
    stdout = io.StringIO()
    monkeypatch.setattr(module, "BrowserWorker", lambda *_: worker)
    monkeypatch.setattr(module.sys, "stdin", SimpleNamespace(buffer=source))
    monkeypatch.setattr(module.sys, "stdout", stdout)
    monkeypatch.setattr(module, "STARTUP_TIMEOUT_SECONDS", 0.02)
    asyncio.run(module.serve("playwright", False))
    expected = module.startup_receipt(
        "cdp_session",
        code="timeout" if timeout else "os_error",
        errno=None if timeout else errno.EIO,
    )
    assert json.loads(stdout.getvalue()) == expected
    assert "CONNECT token" not in stdout.getvalue()
    assert source.tell() == 0
    worker.close.assert_awaited_once()


def test_startup_exception_publishes_no_sensitive_error_or_command(monkeypatch):
    _startup_failure_fixture(monkeypatch, False)


def test_startup_timeout_publishes_no_sensitive_error_or_command(monkeypatch):
    _startup_failure_fixture(monkeypatch, True)


def test_startup_receipt_does_not_wait_for_playwright_cancellation(monkeypatch):
    import io
    import json
    from types import SimpleNamespace

    from potbot.tools import xpra_browser_worker as module

    async def run():
        worker = module.BrowserWorker("playwright", False)
        cancellation_started = asyncio.Event()
        release = asyncio.Event()
        stdout = io.StringIO()
        source = io.BytesIO(b'{"id":1,"command":{"op":"state"}}\n')

        async def stuck():
            worker.startup_phase = "chromium_launch"
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancellation_started.set()
                # Simulate a driver that waits to terminate its transport.
                await release.wait()
                raise

        async def close():
            await cancellation_started.wait()

        worker.start = stuck
        worker.close = close
        monkeypatch.setattr(module, "BrowserWorker", lambda *_: worker)
        monkeypatch.setattr(module.sys, "stdin", SimpleNamespace(buffer=source))
        monkeypatch.setattr(module.sys, "stdout", stdout)
        monkeypatch.setattr(module, "STARTUP_TIMEOUT_SECONDS", 0.01)
        serving = asyncio.create_task(module.serve("playwright", False))
        try:
            await asyncio.wait_for(cancellation_started.wait(), timeout=1)
            assert json.loads(stdout.getvalue()) == module.startup_receipt(
                "chromium_launch", code="timeout"
            )
            assert source.tell() == 0
            await asyncio.wait_for(serving, timeout=1)
        finally:
            release.set()
            await asyncio.sleep(0)
            await serving

    asyncio.run(run())


def test_startup_checks_page_title_and_actual_cdp_document(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from potbot.tools import xpra_browser_worker as module

    page = SimpleNamespace(bring_to_front=AsyncMock(), on=Mock(), title=AsyncMock(return_value=""))
    commands = []

    async def cdp_send(method, params=None):
        commands.append(method)
        return {"root": {"nodeId": 1}} if method == "DOM.getDocument" else {}

    cdp = SimpleNamespace(on=Mock(), send=cdp_send)
    context = SimpleNamespace(
        new_page=AsyncMock(return_value=page), new_cdp_session=AsyncMock(return_value=cdp)
    )
    browser = SimpleNamespace(new_context=AsyncMock(return_value=context))
    api = SimpleNamespace(chromium=SimpleNamespace(launch=AsyncMock(return_value=browser)))
    monkeypatch.setattr(module, "require_egress_config", lambda: None)
    monkeypatch.setattr(
        module,
        "import_module",
        lambda _: SimpleNamespace(
            async_playwright=lambda: SimpleNamespace(start=AsyncMock(return_value=api))
        ),
    )
    worker = module.BrowserWorker("playwright", False)
    asyncio.run(worker.start())
    assert worker.startup_phase == "ready"
    assert commands == [
        "DOM.enable",
        "CSS.enable",
        "Overlay.enable",
        "Accessibility.enable",
        "DOM.getDocument",
    ]
    page.title.assert_awaited_once()


def test_audited_cold_start_budget_layers():
    from potbot.tools import xpra_browser_control as control
    from potbot.tools import xpra_browser_worker as worker

    assert worker.CHROMIUM_LAUNCH_TIMEOUT_SECONDS == 90
    assert worker.STARTUP_TIMEOUT_SECONDS >= worker.CHROMIUM_LAUNCH_TIMEOUT_SECONDS + 30
    assert control.MAX_STARTUP_SECONDS >= worker.STARTUP_TIMEOUT_SECONDS + 30
    assert control.MAX_STARTUP_SECONDS <= 150
