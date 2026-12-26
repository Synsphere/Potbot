"""Genuine Unix-socket ticket test, without opening a production browser."""

import os
import socket
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from potbot.controller.browser_login import LoginGrant
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError
from potbot.tools.agent_xpra_streams import AgentXpraTicketAuthority
from potbot.tools.browser_session_leases import BrowserSessionCoordinator


@unittest.skipUnless(hasattr(os, "getuid"), "requires Unix socket ownership")
class PrivateWindowTicketTest(unittest.TestCase):
    def test_private_ticket_is_one_use_owner_only_same_original_socket(self):
        workspace, principal, agent = uuid4(), uuid4(), uuid4()
        session = "a" * 32
        c = BrowserSessionCoordinator(workspace, principal)
        lease = c.reserve(session, owner_kind="agent", owner_id=agent)
        actor = WorkspaceContext(workspace, principal)
        grant = LoginGrant(
            uuid4(),
            actor,
            session,
            "https://login.example.com",
            uuid4(),
            "a" * 64,
            time.time() + 90,
            ("passkey",),
        )
        active = [True]
        origin = [grant.origin]
        with tempfile.TemporaryDirectory(prefix="potbot-private-ticket-") as directory:
            path = Path(directory) / "xpra.sock"
            with socket.socket(socket.AF_UNIX) as sock:
                sock.bind(str(path))
                sock.listen()

                class Apps:
                    workspace_id = workspace
                    principal_id = principal
                    agent_displays = object()

                    def agent_stream_socket(self, a, s):
                        if (a, s) != (agent, session) or not c.ordinary_view_allowed(s):
                            raise ScopeDeniedError("not ordinary view")
                        return path

                    def private_agent_stream_socket(self, a, s, **kw):
                        if (a, s) != (agent, session) or kw["lease_token"] != lease.token:
                            raise ScopeDeniedError("private scope")
                        if not c.private_sign_in_allowed(
                            s,
                            kw["handoff"],
                            principal_id=kw["principal_id"],
                            current_origin=origin[0],
                        ):
                            raise ScopeDeniedError("private authority changed")
                        return path, origin[0]

                    def register_private_agent_stream(self, a, s, **kw):
                        self.private_agent_stream_socket(a, s, **kw)
                        return c.open_private_view(
                            s,
                            kw["lease_token"],
                            kw["handoff"],
                            agent_id=a,
                            principal_id=kw["principal_id"],
                            current_origin=origin[0],
                        )

                    def private_agent_stream_live(self, a, s, viewer, **kw):
                        self.private_agent_stream_socket(a, s, **kw)
                        return c.private_view_live(
                            s,
                            kw["handoff"],
                            viewer,
                            principal_id=kw["principal_id"],
                            current_origin=origin[0],
                        )

                    def private_operator_browser_input(self, a, s, viewer, event, **kw):
                        with c.private_input_operation(
                            s,
                            kw["lease_token"],
                            kw["handoff"],
                            viewer,
                            agent_id=a,
                            principal_id=kw["principal_id"],
                            current_origin=origin[0],
                        ):
                            self.last_input = event
                            return {"status": "sent"}

                    def close_private_agent_stream(self, s, handoff, viewer):
                        c.close_private_view(s, handoff, viewer)

                auth = AgentXpraTicketAuthority(
                    SimpleNamespace(
                        workspace_id=workspace, readonly_mode=True, environment=lambda: {}
                    ),
                    Apps(),
                )
                old = auth.issue(agent, session)
                handoff = c.begin_private_sign_in(
                    session,
                    lease.token,
                    agent_id=agent,
                    grant=grant,
                    still_granted=lambda: active[0],
                )
                kwargs = dict(handoff=handoff, principal_id=principal, lease_token=lease.token)
                with self.assertRaises(ScopeDeniedError):
                    auth.consume(old["ticket"])
                with self.assertRaises(ScopeDeniedError):
                    auth.issue_private(agent, session, **{**kwargs, "principal_id": uuid4()})
                ticket = auth.issue_private(agent, session, **kwargs)
                self.assertTrue(ticket["privateSignIn"] and ticket["viewOnly"])
                self.assertNotIn(lease.token, repr(ticket))
                self.assertNotIn(str(handoff), repr(ticket))
                binding = auth.consume(ticket["ticket"])
                self.assertEqual(binding.socket, path)
                self.assertNotIn(lease.token, repr(binding))
                self.assertTrue(auth.still_live(binding))
                with self.assertRaises(ScopeDeniedError):
                    auth.private_input(ticket["inputToken"], {"kind": "key", "key": "Tab"})
                auth.activate_input(binding)
                self.assertEqual(
                    auth.private_input(ticket["inputToken"], {"kind": "key", "key": "Tab"}),
                    {"status": "sent"},
                )
                with self.assertRaises(ScopeDeniedError):
                    auth.consume(ticket["ticket"])
                duplicate = auth.issue_private(agent, session, **kwargs)
                with self.assertRaises(ScopeDeniedError):
                    auth.consume(duplicate["ticket"])
                with socket.socket(socket.AF_UNIX) as client:
                    client.connect(str(binding.socket))
                    upstream, _ = sock.accept()
                    with upstream:
                        origin[0] = "https://other.example.com"
                        self.assertFalse(auth.still_live(binding))
                        with self.assertRaises(ScopeDeniedError):
                            auth.private_input(ticket["inputToken"], {"kind": "key", "key": "Tab"})
                auth.release(binding)
                origin[0] = grant.origin
                c.complete_private_sign_in(
                    session,
                    handoff,
                    principal_id=principal,
                    current_origin=lambda: origin[0],
                    independently_verified=lambda: True,
                    private_input_closed=lambda: True,
                )
                self.assertFalse(auth.still_live(binding))


if __name__ == "__main__":
    unittest.main()
