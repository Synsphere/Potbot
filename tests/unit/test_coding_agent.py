"""Coding decisions are contracts, never ambient command authority."""

from __future__ import annotations

import threading
from uuid import uuid4

import pytest

from potbot.domain.coding_actions import EXAMPLES, Call, admit, read_batch, replace_text
from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.domain.model_proposals import ControllerIdentity
from potbot.tools.coding_sandbox import CodingSandbox, WorkspaceSandbox, portable


def parse(obj):
    return admit(obj, ControllerIdentity(*(uuid4() for _ in range(6))), tuple(EXAMPLES))


@pytest.mark.parametrize(
    "value",
    [
        {"tool": "run_commands", "argv": ["pwd"]},
        {"tool": "list_files", "offset": True},
        {"tool": "list_files", "workspace": "elsewhere"},
        {"tool": "read_files", "paths": []},
        {"tool": "read_files", "paths": ["a"], "count": 101},
        {"actions": [{"tool": "repo_state", "id": "a"}, {"tool": "list_files", "id": "a"}]},
        {"actions": [{"tool": "apply_patch", "path": "a.py", "old": "a", "new": "b"}] * 2},
        {"actions": [{"tool": "run_checks"}, {"tool": "repo_state"}]},
        {"actions": []},
        {"tool": "unknown"},
    ],
)
def test_untrusted_frames_fail_before_effects(value):
    with pytest.raises(InvalidInputError):
        parse(value)


def test_parallel_reads_match_ids_and_enforce_line_ranges():
    rendezvous = threading.Barrier(2, timeout=3)

    class Probe(dict):
        def __getitem__(self, name):
            rendezvous.wait()
            return super().__getitem__(name)

    batch = parse(
        {
            "actions": [
                {"id": k, "tool": "read_files", "paths": [k], "start": 2, "count": 1}
                for k in ("a", "b")
            ]
        }
    )
    results = read_batch(batch, Probe(a="1\n2\n3", b="4\n5\n6"), {}, [])
    assert [(r["id"], r["result"]["files"][r["id"]]["text"]) for r in results] == [
        ("a", "2\n"),
        ("b", "5\n"),
    ]
    reads = parse(
        {
            "actions": [
                {"tool": "read_files", "paths": ["../x"]},
                {"tool": "search_codebase", "query": "(a*)+", "regex": True},
                {"tool": "find_symbol", "name": "add"},
            ]
        }
    )
    evidence = read_batch(reads, {"a": "def add(x): pass"}, {}, [])
    assert evidence[0]["error"] == evidence[1]["error"] == "invalid_input"
    assert evidence[2]["result"]["items"] == ["a:1: def add(x): pass"]
    with pytest.raises(ScopeDeniedError):
        read_batch([Call("a", "run_checks", {})], {}, {}, [])


@pytest.mark.parametrize(
    "name",
    [
        "../other",
        "/root",
        "/etc/passwd",
        "a//b",
        "a/.git/config",
        "x\\x",
        "NUL",
        "CON.txt",
        "a:b",
        "x/../z",
        "../candidates",
        "a.",
    ],
)
def test_workspace_path_rejected(name):
    with pytest.raises(InvalidInputError):
        portable(name)


def test_patch_is_exact_relative_to_baseline():
    files = {"source.py": "a=b\r\nc=d\r\n", "tests/a.py": "a=b\n", "README.md": "a=b\n"}
    change = {"old": "a=b", "new": "a=c"}
    for path in ("tests/a.py", "README.md", "../outside.py", "another.py"):
        with pytest.raises(ScopeDeniedError):
            replace_text(files, {}, dict(path=path, **change))
    updated, diff = replace_text(files, {}, dict(path="source.py", **change))
    assert updated == {"source.py": "a=c\r\nc=d\r\n"} and "+a=c\r\n" in diff
    with pytest.raises(InvalidInputError):
        replace_text(files, updated, dict(path="source.py", **change))
    assert files["source.py"].startswith("a=b")


def test_scope_change_fails_before_dispatch(tmp_path, monkeypatch):
    # Inherit the fixture ACL on Windows. Only repository roots are needed here.
    for name in ("active", "different"):
        (tmp_path / name / "repository").mkdir(parents=True)
    root = WorkspaceSandbox.existing(tmp_path / "active")
    other = WorkspaceSandbox.existing(tmp_path / "different")
    active = [root]
    adapter = CodingSandbox(lambda: active[0], "demo")
    monkeypatch.setattr(
        "potbot.tools.coding_sandbox.subprocess.run",
        lambda *a, **k: pytest.fail("attempted fallback"),
    )
    with pytest.raises(ScopeDeniedError):
        adapter._call(other.path("repository"), "inspect", {})
    active[0] = other
    with pytest.raises(ScopeDeniedError):
        adapter.capture(False)


def test_editing_and_reasoning_are_separate_grants():
    from potbot.controller.home_coding import HomeCoding
    from potbot.models.hosted_policy import HostedPolicy, RateRule

    rule = RateRule("ollama", "model:1b", 0, 0, ("reasoning",), ollama_manifest_sha256="b" * 64)
    policy = HostedPolicy(rules=(rule,))
    assert not HomeCoding(None, policy).models()
    with pytest.raises(ScopeDeniedError):
        policy.rule("ollama", "model:1b", "coding")
    with pytest.raises(InvalidInputError):
        RateRule("ollama", "model:1b", 1, 0, ("coding",), ollama_manifest_sha256="b" * 64)


def test_native_coding_never_submits_across_owners():
    from potbot.desktop_coding import request_coding
    from potbot.desktop_settings_client import NativeConnection, NativeSettingsClient

    connection = NativeConnection(
        str(uuid4()), "Local", "http://127.0.0.1:3400", "x" * 40, principal_id=str(uuid4())
    )
    client = NativeSettingsClient(connection, lambda *a: pytest.fail("cross-workspace call"))
    with pytest.raises(ScopeDeniedError):
        request_coding("start", {}, (str(uuid4()), str(uuid4())), client=client)
