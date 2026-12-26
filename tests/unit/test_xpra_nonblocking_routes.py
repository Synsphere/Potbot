"""The Xpra HTTP loop must stay live while a durable browser operation waits."""

from __future__ import annotations

import asyncio
import sys
import threading
from uuid import uuid4

import httpx
import pytest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Xpra server requires Linux")


@pytest.mark.parametrize("operation", ["launch", "lease", "browser"])
def test_durable_operator_command_does_not_block_health(operation):
    from potbot.tools.x11_workspace_server import create_app

    entered, release = threading.Event(), threading.Event()
    loop_thread = threading.get_ident()
    calls = []
    session = "a" * 32

    class Server:
        workspace_id = uuid4()
        readonly_mode = True

        def environment(self):
            return {}

    class Apps:
        def block(self, name):
            calls.append((name, threading.get_ident()))
            entered.set()
            assert release.wait(5), "Test failed to release durable operation"
            return {"id": session}

        def start(self, kind):
            assert kind == "controlled-browser"
            return self.block("launch")

        def browser_reservation(self, identifier, action, token):
            assert (identifier, action, token) == (session, "acquire", None)
            return self.block("lease")

        def browser_command(self, identifier, command, *, lease_token=None):
            assert identifier == session and command == {"op": "state"}
            assert lease_token == "l" * 32
            return self.block("browser")

    async def exercise():
        headers = {"Authorization": "Bearer " + "t" * 40}
        if operation == "launch":
            path, payload = "/v1/xpra/apps", {"kind": "controlled-browser"}
        elif operation == "lease":
            path, payload = f"/v1/xpra/apps/{session}/browser/lease", {"action": "acquire"}
        else:
            path, payload = f"/v1/xpra/apps/{session}/browser", {"op": "state"}
            headers["X-Potbot-Browser-Lease"] = "l" * 32
        app = create_app(Server(), "t" * 40, "http://localhost:3100", Apps())
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            task = asyncio.create_task(client.post(path, headers=headers, json=payload))
            try:
                assert await asyncio.to_thread(entered.wait, 2)
                assert calls == [(operation, calls[0][1])] and calls[0][1] != loop_thread
                health = await asyncio.wait_for(
                    client.get("/v1/xpra/status", headers=headers), timeout=2
                )
                assert health.status_code == 200 and health.json()["available"] is True
                assert not task.done(), "Durable operation should still be waiting"
            finally:
                release.set()
                reply = await asyncio.wait_for(task, timeout=5)
            assert reply.status_code == (201 if operation == "launch" else 200)
            assert len(calls) == 1

    asyncio.run(exercise())
