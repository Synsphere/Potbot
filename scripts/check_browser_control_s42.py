#!/usr/bin/env python3
"""Browser-control source admission checklist (NOT a host qualification).

This only verifies source-level invariants. Real Xpra, WSL/Bubblewrap,
PostgreSQL artifact readback, and cross-agent isolation require live acceptance.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from collections.abc import Callable
from pathlib import Path

REQUIRED = (
    "src/potbot/tools/xpra_browser_worker.py",
    "src/potbot/tools/xpra_browser_control.py",
    "src/potbot/tools/agent_xpra_displays.py",
    "src/potbot/tools/xpra_app_sessions.py",
    "src/potbot/tools/agent_xpra_streams.py",
    "src/potbot/tools/x11_workspace_server.py",
    "src/potbot/tools/browser_session_leases.py",
    "src/potbot/tools/browser_evidence.py",
    "src/potbot/tools/browser_https_routes.py",
    "frontend/src/components/AgentXpraStreams.tsx",
    "frontend/src/lib/agent-xpra-hub.ts",
    "frontend/src/lib/agent-xpra-contract.ts",
    "frontend/src/lib/xpra-contract.ts",
    "frontend/tests/agent-xpra-s41.test.mjs",
    "frontend/tests/agent-xpra-s42.test.mjs",
    "tests/unit/test_agent_xpra_streams_s41.py",
    "tests/unit/test_browser_control_completion_s42.py",
)


def _same(node: ast.AST, expected: ast.AST) -> bool:
    return ast.dump(node, include_attributes=False) == ast.dump(expected, include_attributes=False)


def _expr(node: ast.AST, source: str) -> bool:
    return _same(node, ast.parse(source, mode="eval").body)


def _stmt(node: ast.AST, source: str) -> bool:
    return _same(node, ast.parse(source).body[0])


def _function(root: ast.AST, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    nodes = [
        n
        for n in ast.walk(root)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name
    ]
    if len(nodes) != 1:
        raise ValueError("missing or ambiguous checked function")
    return nodes[0]


def _guard(node: ast.AST, test: str, reject: str = "ScopeDeniedError") -> bool:
    if not isinstance(node, ast.If) or not _expr(node.test, test) or node.orelse:
        return False
    last = node.body[-1]
    if reject == "return":
        return isinstance(last, ast.Return) and last.value is None
    return (
        isinstance(last, ast.Raise)
        and isinstance(last.exc, ast.Call)
        and _expr(last.exc.func, reject)
    )


def _position(body: list[ast.stmt], match: Callable[[ast.stmt], bool]) -> int:
    # Match is internal and deliberately limited to the current statement list,
    # not nested functions, comments, strings or unreachable alternate branches.
    positions = [i for i, node in enumerate(body) if match(node)]
    if len(positions) != 1:
        raise ValueError("missing or ambiguous checked statement")
    return positions[0]


def _private_display_mode(source: str) -> bool:
    pools = [
        n
        for n in ast.parse(source).body
        if isinstance(n, ast.ClassDef) and n.name == "AgentXpraDisplayPool"
    ]
    if len(pools) != 1:
        return False
    acquire, prepare, protocol = (
        _function(pools[0], name) for name in ("acquire", "prepare", "protocol_socket")
    )
    for method in (acquire, prepare, protocol):
        if not any(
            arg.arg == "owner_control"
            and isinstance(default, ast.Constant)
            and default.value is False
            for arg, default in zip(method.args.kwonlyargs, method.args.kw_defaults, strict=True)
        ):
            return False
    factory = [
        n
        for n in ast.walk(acquire)
        if isinstance(n, ast.Call) and _expr(n.func, "self.server_factory")
    ]
    if len(factory) != 1 or not any(
        k.arg == "readonly_mode" and _expr(k.value, "not owner_control")
        for k in factory[0].keywords
    ):
        return False
    _position(acquire.body, lambda n: _guard(n, "type(owner_control) is not bool"))
    if not any(
        _guard(
            n,
            "existing.home_name != home.directory or existing.owner_control != owner_control",
            "StateMismatchError",
        )
        for n in ast.walk(acquire)
    ):
        return False

    # Read-only by default; the only owner-control acquire path must follow
    # both a validated private gateway and the audited dedicated-worker guard.
    selected = _position(
        prepare.body,
        lambda n: _stmt(
            n,
            "display = self.acquire(agent_id, owner_control=True) "
            "if owner_control else self.acquire(agent_id)",
        ),
    )
    if (
        sum(isinstance(n, ast.Call) and _expr(n.func, "self.acquire") for n in ast.walk(prepare))
        != 2
    ):
        return False
    for outer, inner in (
        (
            "gateway_override is not None",
            "not isinstance(gateway_override, ApprovedBrowserGateway) or gateway_override.expired",
        ),
        (
            "scoped_worker",
            "not controlled_browser_recipe(argv) or "
            "getattr(getattr(factory, 'config', None), 'scoped_launcher', None) is None",
        ),
        (
            "owner_control is not False",
            "owner_control is not True or gateway_override is None or not scoped_worker "
            "or not controlled_browser_recipe(argv)",
        ),
    ):
        _position(
            prepare.body[:selected],
            lambda n, outer=outer, inner=inner: (
                isinstance(n, ast.If)
                and _expr(n.test, outer)
                and not n.orelse
                and any(_guard(g, inner) for g in n.body)
            ),
        )
    return any(
        _guard(
            n,
            "type(owner_control) is not bool or display is None or "
            "display.owner_control != owner_control or "
            "display.server.readonly_mode is not (not owner_control)",
            "CapabilityUnavailableError",
        )
        for n in ast.walk(protocol)
    )


def _ws_admission(source: str) -> bool:
    handler = _function(ast.parse(source), "agent_xpra_websocket")
    if not isinstance(handler, ast.AsyncFunctionDef) or not any(
        _expr(n, "app.websocket('/v1/xpra/agent/ws')") for n in handler.decorator_list
    ):
        return False
    index = _position(handler.body, lambda n: isinstance(n, ast.Try))
    attempt = handler.body[index]
    assert isinstance(attempt, ast.Try)
    for condition in (
        "len(ws.query_params.multi_items()) != 1 "
        "or ws.query_params.multi_items()[0][0] != 'ticket'",
        "ws.headers.get('origin') not in allowed_origins or agent_streams is None "
        "or (operator_fence is not None and not await run_in_threadpool(operator_fence.healthy))",
    ):
        _position(
            handler.body[:index],
            lambda n, condition=condition: (
                _guard(n, condition, "return")
                and isinstance(n, ast.If)
                and _stmt(n.body[0], "await ws.close(code=4403)")
            ),
        )
    body = attempt.body
    consume = _position(
        body,
        lambda n: _stmt(
            n,
            "ticket = await run_in_threadpool(agent_streams.consume, ws.query_params.get('ticket', ''))",
        ),
    )
    connection = _position(
        body,
        lambda n: (
            isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "upstream" for t in n.targets)
            and isinstance(n.value, ast.Await)
            and isinstance(n.value.value, ast.Call)
            and _expr(n.value.value.func, "websockets.unix_connect")
            and bool(n.value.value.args)
            and _expr(n.value.value.args[0], "str(ticket.socket)")
        ),
    )
    live = _position(
        body,
        lambda n: _guard(
            n, "not await run_in_threadpool(agent_streams.still_live, ticket)", "return"
        ),
    )
    accept = _position(
        body,
        lambda n: (
            isinstance(n, ast.Expr)
            and isinstance(n.value, ast.Await)
            and isinstance(n.value.value, ast.Call)
            and _expr(n.value.value.func, "ws.accept")
        ),
    )
    activate = _position(
        body, lambda n: _stmt(n, "await run_in_threadpool(agent_streams.activate_input, ticket)")
    )
    if (
        not consume < connection < live < accept < activate
        or sum(isinstance(n, ast.Call) and _expr(n.func, "ws.accept") for n in ast.walk(handler))
        != 1
    ):
        return False
    # Do not accept merely because the admission check exists somewhere in
    # the function. Revalidate owner input and the periodic monitor too.
    return all(
        any(_guard(n, condition, "return") for n in ast.walk(_function(handler, name)))
        for name, condition in (
            (
                "native_to_agent",
                "ticket.owner_control and not await asyncio.to_thread(agent_streams.still_live, ticket)",
            ),
            ("check_owner", "not await asyncio.to_thread(agent_streams.still_live, ticket)"),
        )
    )


def audit(root: Path) -> dict[str, object]:
    failures = []
    checked = []
    files = {}
    for name in REQUIRED:
        path = root / name
        if not path.is_file() or path.is_symlink():
            failures.append(f"missing or redirected: {name}")
            continue
        files[name] = path.read_text(encoding="utf8")
        checked.append(name)
        if name.endswith(".py"):
            try:
                ast.parse(files[name], filename=name)
            except SyntaxError:
                failures.append(f"invalid Python source: {name}")

    clauses = {
        "private Agent Xpra display pool": (
            "src/potbot/tools/agent_xpra_displays.py",
            ("--tmpfs", "--ro-bind-data"),
        ),
        "agent browser command lease": (
            "src/potbot/tools/xpra_app_sessions.py",
            ("agent_browser_reservation(", "actor_agent_id", "agent_stream_socket("),
        ),
        "view-only ticket cannot be replayed": (
            "src/potbot/tools/agent_xpra_streams.py",
            ("_pending.pop(ticket, None)", "created_ns", "still_live("),
        ),
        "monotonic stream epochs": (
            "frontend/src/lib/agent-xpra-hub.ts",
            (
                "private nextEpoch = 0;",
                "const epoch = ++this.nextEpoch;",
                "this.streams.get(sessionId)?.epoch !== epoch",
            ),
        ),
        "rendered bitmap cleanup": (
            "frontend/src/components/AgentXpraStreams.tsx",
            (
                "data.bitmap.close()",
                "clearTimeout(readyWatchdog)",
                "hub.disconnected(session.id, epoch || undefined)",
            ),
        ),
        "read-only Xpra control stream": (
            "frontend/src/lib/agent-xpra-hub.ts",
            ('"frame" | "visibility"', 'this.send(w.sessionId, w.id, "frame")'),
        ),
        "strict browser command validation": (
            "src/potbot/tools/xpra_browser_worker.py",
            ("validate_command(", "CDP_READ", "CDP_INPUT", "ALLOWED_ROLES"),
        ),
        "bounded browser commands": (
            "src/potbot/tools/xpra_browser_control.py",
            ("MAX_REQUEST", "MAX_REPLY", "session fenced"),
        ),
    }
    for label, (path, tokens) in clauses.items():
        content = files.get(path, "")
        if not all(token in content for token in tokens):
            failures.append(f"source invariant missing: {label}")
    for label, path, check in (
        (
            "private Agent Xpra display pool",
            "src/potbot/tools/agent_xpra_displays.py",
            _private_display_mode,
        ),
        ("agent WebSocket admission", "src/potbot/tools/x11_workspace_server.py", _ws_admission),
    ):
        try:
            valid = path in files and check(files[path])
        except (SyntaxError, ValueError):
            valid = False
        if not valid:
            failures.append(f"source invariant missing: {label}")
    return {
        "schema": "potbot-browser-source-audit/v1",
        "source_checks_passed": not failures,
        "live_host_qualified": False,
        "checked_files": len(checked),
        "failures": failures,
        "host_gates": [
            "private Xpra/Xdummy multi-agent isolation",
            "Bubblewrap mount and AF_UNIX capability validation",
            "real Chromium and operator-owned CONNECT broker",
            "PostgreSQL evidence readback and principal RLS",
            "operator epoch recovery and uncertain action fencing",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    try:
        outcome = audit(args.root.resolve(strict=True))
    except (OSError, UnicodeError):
        print("browser audit failed: unable to read project sources", file=sys.stderr)
        return 2
    data = json.dumps(outcome, indent=2, sort_keys=True) + "\n"
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(data, encoding="utf8")
    print(data)
    return 0 if outcome["source_checks_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
