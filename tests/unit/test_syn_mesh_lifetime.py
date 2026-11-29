"""Public owned-process doubles distinguish a relay fault from session custody."""

from types import SimpleNamespace
from uuid import uuid4

from potbot.syn_release.agent import AgentSession
from potbot.syn_release.mesh import SynPrivateMesh


def test_relay_fault_does_not_claim_the_private_session_is_closed_or_unlocked():
    relay_code = [None]
    session_code = [None]
    session = AgentSession(SimpleNamespace(pid=456, poll=lambda: session_code[0]))
    mesh = SynPrivateMesh.__new__(SynPrivateMesh)
    mesh._started = True
    mesh._closed = False
    mesh._process = SimpleNamespace(pid=123, poll=lambda: relay_code[0])
    agent = uuid4()
    mesh._participants = {
        agent: SimpleNamespace(session=session, deployment=SimpleNamespace(uid=24000))
    }
    assert mesh.lifetime_status()["ready"] is True
    relay_code[0] = 2
    fault = mesh.lifetime_status()
    assert fault["ready"] is False and fault["relay_exit_code"] == 2
    assert fault["private_sessions_alive"] is True
    assert fault["keystore_unlock_inferred"] is False
    assert fault["participants"][str(agent)]["session_pid"] == 456
    session_code[0] = 2
    ended = mesh.lifetime_status()
    assert ended["ready"] is False and ended["private_sessions_alive"] is False
