"""Windows GUI bootstrap must never pass spaced npm.cmd paths through cmd.exe."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from potbot import frontend_worker
from potbot.domain.errors import CapabilityUnavailableError


def _installed_node(tmp_path: Path) -> tuple[Path, Path, Path]:
    # A genuine C:\\Program Files layout is not required to reproduce the
    # quoting regression: a space inside any component exercises the contract.
    location = tmp_path / "Program Files" / "nodejs"
    location.mkdir(parents=True)
    node = location / "node.exe"
    npm = location / "npm.cmd"
    cli = location / "node_modules" / "npm" / "bin" / "npm-cli.js"
    cli.parent.mkdir(parents=True)
    for file in (node, npm, cli):
        file.write_text("test placeholder", encoding="utf-8")
    return node, npm, cli


def test_windows_npm_uses_node_js_directly_for_spaced_paths(monkeypatch, tmp_path: Path):
    node, npm, cli = _installed_node(tmp_path)
    seen = []

    def run(command, **kwargs):
        seen.append((command, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(frontend_worker, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(frontend_worker.subprocess, "run", run)
    env = {"PATH": "test"}
    frontend_worker._run_npm(
        npm, ["ci", "--no-audit", "--no-fund"], cwd=tmp_path, env=env, node=node
    )
    frontend_worker._run_npm(npm, ["run", "build"], cwd=tmp_path, env=env, node=node)
    assert [item[0] for item in seen] == [
        [str(node), str(cli), "ci", "--no-audit", "--no-fund"],
        [str(node), str(cli), "run", "build"],
    ]
    assert all(item[1]["cwd"] == tmp_path and item[1]["env"] is env for item in seen)
    assert all("cmd.exe" not in item[0] for item in seen)


def test_windows_without_npm_cli_fails_before_starting_any_process(monkeypatch, tmp_path):
    node, npm, cli = _installed_node(tmp_path)
    cli.unlink()
    monkeypatch.setattr(frontend_worker, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(
        frontend_worker.subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("Do not run broken npm.cmd"),
    )
    with pytest.raises(CapabilityUnavailableError, match="npm-cli.js"):
        frontend_worker._run_npm(npm, ["ci"], cwd=tmp_path, env={}, node=node)


def test_posix_npm_still_executes_its_native_binary(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(frontend_worker, "os", SimpleNamespace(name="posix"))
    monkeypatch.setattr(
        frontend_worker.subprocess,
        "run",
        lambda command, **kw: (calls.append(command), SimpleNamespace(returncode=0))[1],
    )
    npm = tmp_path / "node runtime" / "bin" / "npm"
    frontend_worker._run_npm(npm, ["ci"], cwd=tmp_path, env={})
    assert calls == [[str(npm), "ci"]]


def test_frontend_fingerprint_prunes_generated_trees_and_preserves_the_build_key(
    monkeypatch, tmp_path
):
    from hashlib import sha256

    frontend = tmp_path / "frontend"
    files = {
        "src/index.ts": b"export const ready = true;",
        "package-lock.json": b"{}",
    }
    for name, payload in {
        **files,
        ".env.local": b"unused",
        ".next/cache/build.js": b"generated",
        "node_modules/next/index.js": b"dependency",
        "src/.potbot/private/build.js": b"not frontend source",
    }.items():
        target = frontend / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
    real_walk = frontend_worker.os.walk

    def observe(directory):
        for current, directories, filenames in real_walk(directory):
            assert not set(Path(current).relative_to(frontend).parts) & {
                ".next",
                "node_modules",
                ".potbot",
            }
            yield current, directories, filenames

    def source_tree_only(path, *args, **kwargs):
        pytest.fail(f"The frontend fingerprint recursively searched {path}")

    monkeypatch.setattr(frontend_worker.os, "walk", observe)
    monkeypatch.setattr(Path, "rglob", source_tree_only)
    expected = sha256()
    for path in sorted(Path(name) for name in files):
        expected.update(str(path).encode() + b"\0")
        expected.update((frontend / path).read_bytes())
    assert frontend_worker._frontend_fingerprint(frontend) == expected.hexdigest()
