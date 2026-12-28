"""Structural S42 admission checks must reject security-relevant source mutations."""

from pathlib import Path

import pytest

from scripts import check_browser_control_s42 as checker

ROOT = Path(__file__).resolve().parents[2]


def _source(file: str) -> str:
    return (ROOT / "src" / "potbot" / "tools" / file).read_text(encoding="utf-8")


def test_current_source_admission_passes_without_claiming_live_qualification():
    result = checker.audit(ROOT)
    assert result["source_checks_passed"] is True
    assert result["live_host_qualified"] is False


@pytest.mark.parametrize(
    ("file", "old", "new"),
    [
        ("agent_xpra_displays.py", "readonly_mode=not owner_control", "readonly_mode=False"),
        ("agent_xpra_displays.py", "readonly_mode=not owner_control", "readonly_mode=True"),
        ("agent_xpra_displays.py", "or gateway_override is None", "or False"),
        ("agent_xpra_displays.py", "or not scoped_worker", "or False"),
        (
            "agent_xpra_displays.py",
            "or display.server.readonly_mode is not (not owner_control)",
            "or False",
        ),
        (
            "x11_workspace_server.py",
            "if not await run_in_threadpool(agent_streams.still_live, ticket):",
            "if not run_in_threadpool(agent_streams.still_live, ticket):",
        ),
        (
            "x11_workspace_server.py",
            "if not await run_in_threadpool(agent_streams.still_live, ticket):",
            "if await run_in_threadpool(agent_streams.still_live, ticket):",
        ),
        (
            "x11_workspace_server.py",
            "            if not await run_in_threadpool(agent_streams.still_live, ticket):\n"
            "                return\n"
            '            await ws.accept(subprotocol="binary" if "binary" in ws.scope["subprotocols"] else None)',
            '            await ws.accept(subprotocol="binary" if "binary" in ws.scope["subprotocols"] else None)\n'
            "            if not await run_in_threadpool(agent_streams.still_live, ticket):\n"
            "                return",
        ),
        (
            "x11_workspace_server.py",
            "if not await asyncio.to_thread(agent_streams.still_live, ticket):",
            "if False:",
        ),
        (
            "x11_workspace_server.py",
            "len(ws.query_params.multi_items()) != 1",
            "False",
        ),
    ],
)
def test_source_admission_rejects_mutated_authority_or_liveness(file, old, new):
    original = _source(file)
    assert old in original
    mutated = original.replace(old, new, 1)
    # A legacy textual token in a comment cannot satisfy the AST gate.
    mutated += "\n# readonly_mode=True; agent_streams.still_live(ticket)\n"
    # Run the same AST checks the source audit invokes, including fail-closed
    # missing or ambiguous statements.
    check = checker._private_display_mode if file.startswith("agent_") else checker._ws_admission
    try:
        valid = check(mutated)
    except (SyntaxError, ValueError):
        valid = False
    assert not valid
