"""Host-side same-window sign-in lease contract; no credentials or network."""

import time
import unittest
from uuid import uuid4

from potbot.controller.browser_login import LoginGrant
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import ScopeDeniedError, StateMismatchError
from potbot.tools.browser_session_leases import BrowserSessionCoordinator


class PrivateSignInTest(unittest.TestCase):
    def setUp(self):
        self.ws, self.principal, self.agent = uuid4(), uuid4(), uuid4()
        self.now = [100.0]
        self.c = BrowserSessionCoordinator(self.ws, self.principal, clock=lambda: self.now[0])
        self.session = "a" * 32
        self.lease = self.c.reserve(self.session, owner_kind="agent", owner_id=self.agent)
        self.grant = LoginGrant(
            uuid4(),
            WorkspaceContext(self.ws, self.principal),
            self.session,
            "https://login.example.com",
            uuid4(),
            "a" * 64,
            time.time() + 300,
            ("passkey",),
        )
        self.active = True
        self.handoff = self.c.begin_private_sign_in(
            self.session,
            self.lease.token,
            agent_id=self.agent,
            grant=self.grant,
            still_granted=lambda: self.active,
        )

    def allowed(self, origin="https://login.example.com", principal=None):
        return self.c.private_sign_in_allowed(
            self.session,
            self.handoff,
            principal_id=principal or self.principal,
            current_origin=origin,
        )

    def resume(self, verified=lambda: True, closed=lambda: True):
        self.c.complete_private_sign_in(
            self.session,
            self.handoff,
            principal_id=self.principal,
            current_origin=lambda: self.grant.origin,
            independently_verified=verified,
            private_input_closed=closed,
        )

    def test_same_session_original_agent_resumes_only_after_verification(self):
        self.assertTrue(self.allowed())
        for command in ("observation", "action", "capture"):
            with self.assertRaises(ScopeDeniedError):
                with self.c.operation(self.session, self.lease.token):
                    self.fail(command)
        with self.assertRaises(ScopeDeniedError):
            self.c.release(self.session, self.lease.token)
        with self.assertRaises(ScopeDeniedError):
            self.resume(verified=lambda: False)
        with self.assertRaises(ScopeDeniedError):
            self.resume(closed=lambda: False)
        self.resume()
        self.assertFalse(self.allowed())
        with self.c.operation(self.session, self.lease.token) as lease:
            self.assertEqual(lease.owner_id, self.agent)
            self.assertEqual(lease.generation, self.lease.generation)

    def test_mismatched_principal_origin_revocation_and_expiry(self):
        self.assertFalse(self.allowed(principal=uuid4()))
        self.assertFalse(self.allowed("https://login.example.com.evil.test"))
        self.active = False
        self.assertFalse(self.allowed())
        with self.assertRaises(ScopeDeniedError):
            self.resume()
        self.active = True
        self.now[0] += 100
        self.assertFalse(self.allowed())
        with self.assertRaises(ScopeDeniedError):
            self.resume()

    def test_cancel_fences_instead_of_transferring(self):
        self.c.cancel_private_sign_in(self.session, self.handoff, principal_id=self.principal)
        self.assertFalse(self.allowed())
        with self.assertRaises(StateMismatchError):
            self.c.reserve(self.session, owner_kind="operator", owner_id=self.principal)
        with self.assertRaises(ScopeDeniedError):
            self.resume()
        self.c.retired(self.session, process_stopped=True)

    def test_revocation_during_verification_prevents_resume(self):
        def revoke():
            self.active = False
            return True

        with self.assertRaises(ScopeDeniedError):
            self.resume(verified=revoke)
        self.assertFalse(self.allowed())

    def test_ordinary_viewers_must_drain_before_private_rpc(self):
        # New session: register an already-open ordinary relay before the
        # private grant is requested, as well as an unrelated session viewer.
        session = "b" * 32
        original = self.c.reserve(session, owner_kind="agent", owner_id=self.agent)
        viewer = self.c.open_ordinary_view(session)
        other = self.c.open_ordinary_view("c" * 32)
        from dataclasses import replace

        grant = replace(self.grant, session=session, grant_id=uuid4())
        handoff = self.c.begin_private_sign_in(
            session,
            original.token,
            agent_id=self.agent,
            grant=grant,
            still_granted=lambda: True,
        )
        self.assertFalse(self.c.ordinary_view_live(session, viewer))
        self.assertTrue(self.c.ordinary_view_live("c" * 32, other))
        with self.assertRaises(ScopeDeniedError):
            self.c.open_ordinary_view(session)
        with self.assertRaises(ScopeDeniedError):
            self.c.wait_private_views_drained(session, handoff, seconds=0)
        with self.assertRaises(ScopeDeniedError):
            with self.c.private_operation(session, original.token, handoff, agent_id=self.agent):
                self.fail("private RPC started before viewer closure")
        self.c.close_ordinary_view(session, uuid4())
        with self.assertRaises(ScopeDeniedError):
            self.c.wait_private_views_drained(session, handoff, seconds=0)
        self.c.close_ordinary_view(session, viewer)
        self.c.wait_private_views_drained(session, handoff, seconds=0)
        with self.c.private_operation(session, original.token, handoff, agent_id=self.agent):
            pass

    def test_single_owner_private_view_blocks_resume_until_closed(self):
        with self.assertRaises(ScopeDeniedError):
            self.c.open_private_view(
                self.session,
                self.lease.token,
                self.handoff,
                agent_id=self.agent,
                principal_id=uuid4(),
                current_origin=self.grant.origin,
            )
        view = self.c.open_private_view(
            self.session,
            self.lease.token,
            self.handoff,
            agent_id=self.agent,
            principal_id=self.principal,
            current_origin=self.grant.origin,
        )
        with self.assertRaises(ScopeDeniedError):
            self.c.open_private_view(
                self.session,
                self.lease.token,
                self.handoff,
                agent_id=self.agent,
                principal_id=self.principal,
                current_origin=self.grant.origin,
            )
        self.assertTrue(
            self.c.private_view_live(
                self.session,
                self.handoff,
                view,
                principal_id=self.principal,
                current_origin=self.grant.origin,
            )
        )
        with self.assertRaises(ScopeDeniedError):
            self.resume()
        self.c.close_private_view(self.session, self.handoff, uuid4())
        with self.assertRaises(ScopeDeniedError):
            self.resume()
        self.c.close_private_view(self.session, self.handoff, view)
        self.resume()


if __name__ == "__main__":
    unittest.main()
