"""Opt-in disposable headless fixture, not the production Xpra entrypoint."""

from __future__ import annotations

import asyncio
import json
import sys

from playwright.async_api import async_playwright

from potbot.tools.xpra_browser_worker import BrowserWorker

URL = "https://potbot.invalid/cog-fixture"
HTML = """<!doctype html><html><head><title>Private fixture</title></head>
<body><h1>Release report</h1><label for=title>Report title</label>
<input id=title><button id=apply>Apply</button><output id=status>WAITING</output>
<script>
window.receipts=[];
document.querySelector('#apply').addEventListener('click', e=>{
 if (!e.isTrusted) return;
 const val=document.querySelector('#title').value;
 window.receipts.push({trusted:e.isTrusted, value:val});
 document.querySelector('#status').textContent='APPLIED '+val;
});
</script></body></html>"""


def send(value):
    print(json.dumps(value, separators=(",", ":")), flush=True)


async def main():
    worker = BrowserWorker("playwright", False)
    requests = []
    try:
        worker.playwright = await async_playwright().start()
        worker.browser = await worker.playwright.chromium.launch(
            headless=True, args=["--disable-gpu", "--disable-background-networking"]
        )
        worker.context = await worker.browser.new_context(
            viewport={"width": 1280, "height": 800}, service_workers="block", accept_downloads=False
        )

        async def route_request(route):
            requests.append(route.request.url)
            if route.request.url == URL:
                await route.fulfill(status=200, content_type="text/html", body=HTML)
            else:
                await route.abort()

        await worker.context.route("**/*", route_request)
        worker.page = await worker.context.new_page()
        worker.cdp = await worker.context.new_cdp_session(worker.page)
        await worker.cdp.send("DOM.enable")
        await worker.cdp.send("Accessibility.enable")
        send({"ready": True, "browser": worker.browser.version})
        while True:
            line = await asyncio.to_thread(sys.stdin.buffer.readline, 4097)
            if not line:
                break
            if len(line) > 4096:
                raise ValueError("oversize fixture command")
            request = json.loads(line)
            if set(request) == {"id", "verify_fixture"} and request["verify_fixture"] is True:
                value = {
                    "receipts": await worker.page.evaluate("window.receipts"),
                    "requests": requests,
                }
            elif set(request) == {"id", "command"}:
                value = await asyncio.wait_for(worker.execute(request["command"]), timeout=12)
            else:
                raise ValueError("invalid fixture envelope")
            send({"id": request["id"], "result": value})
    finally:
        await worker.close()


if __name__ == "__main__":
    asyncio.run(main())
