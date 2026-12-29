"""Actual Ed25519 registry with synthetic process/socket observations, no GUI launch."""

from __future__ import annotations

import json
from dataclasses import replace
from uuid import uuid4

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.publisher_resident_guard import Listener
from potbot.models import frontend_owner_pin as n


@pytest.fixture
def owned(monkeypatch, tmp_path):
    parent = {100: 50, 200: 100, 300: 100, 400: 200, 401: 400}
    binary = tmp_path.resolve() / "node.exe"
    identities = {
        pid: {
            "pid": pid,
            "creation_ticks": pid + 1000,
            "binary": str(binary if pid >= 400 else tmp_path.resolve() / "python.exe"),
            "binary_sha256": "a" * 64 if pid >= 400 else "b" * 64,
        }
        for pid in parent
    }
    current = {"pid": 100, "generation": "c" * 32, "listeners": (Listener("127.0.0.1", 3100, 401),)}
    monkeypatch.setattr(n.os, "getpid", lambda: current["pid"])
    monkeypatch.setattr(n, "_birth", lambda pid: dict(identities[pid]))
    monkeypatch.setattr(n, "_parent", lambda pid: parent[pid])
    monkeypatch.setattr(n, "_listeners", lambda: current["listeners"])

    def lease(generation):
        if generation != current["generation"]:
            raise InvalidInputError("stale lease")

    monkeypatch.setattr(n, "_lease_alive", lease)
    publication = n.FrontendPublication.create(tmp_path.resolve(), current["generation"])
    assert n._PRIVATE not in publication.readers()
    for k, v in publication.publisher().items():
        monkeypatch.setenv(k, v)
    current["pid"] = 200
    writer = n.FrontendPublisher.from_environment()
    assert writer is not None and n._PRIVATE not in n.os.environ
    assert writer.publish(400, binary, "a" * 64)
    current["pid"] = 300
    resolver = n.FrontendOwnerResolver.from_environment()
    assert resolver is not None
    yield resolver, writer, publication, parent, identities, current, binary


def test_signed_frontend_only_actual_sibling_and_listener(owned):
    resolver, writer, publication, parent, identities, current, binary = owned
    assert resolver(current["listeners"][0])
    assert not resolver(Listener("127.0.0.1", 11453, 401))
    assert not resolver(Listener("0.0.0.0", 3100, 401))
    assert not resolver(Listener("127.0.0.1", 3100, 400))
    current["pid"] = 301
    parent[301] = 50
    assert not resolver(current["listeners"][0])


@pytest.mark.parametrize(
    "mutation", ["birth", "binary", "parent", "lease", "duplicate", "foreign", "tamper", "revoke"]
)
def test_frontend_proof_never_accepts_changed_or_untrusted_owner(owned, mutation):
    resolver, writer, publication, parent, identities, current, binary = owned
    if mutation == "birth":
        identities[401]["creation_ticks"] += 1
    elif mutation == "binary":
        identities[401]["binary_sha256"] = "f" * 64
    elif mutation == "parent":
        parent[401] = 50
    elif mutation == "lease":
        current["generation"] = "d" * 32
    elif mutation == "duplicate":
        current["listeners"] = (current["listeners"][0], current["listeners"][0])
    elif mutation == "foreign":
        current["listeners"] = (Listener("127.0.0.1", 3100, 400),)
    elif mutation == "tamper":
        path = publication.directory / "frontend.json"
        raw = json.loads(path.read_text())
        raw["body"]["node_chain"][-1]["binary_sha256"] = "f" * 64
        path.write_text(json.dumps(raw))
    elif mutation == "revoke":
        writer.revoke()
    assert not resolver(Listener("127.0.0.1", 3100, 401))


def test_publisher_rejects_foreign_listener_or_wrong_binary(owned):
    resolver, writer, publication, parent, identities, current, binary = owned
    current["pid"] = 200
    current["listeners"] = (Listener("127.0.0.1", 3100, 300),)
    with pytest.raises(InvalidInputError):
        writer.publish(400, binary, "a" * 64)
    current["listeners"] = (Listener("127.0.0.1", 3100, 401),)
    with pytest.raises(InvalidInputError):
        writer.publish(400, binary, "f" * 64)


def test_native_exclusive_only_defers_selected_supervisor_children(monkeypatch, tmp_path):
    import sys

    from potbot import service

    if sys.platform != "win32":
        pytest.skip("Windows opt-in service mode")
    config = service.ServiceConfig(str(uuid4()), str(uuid4()), str(tmp_path / "policy.json"))
    path = tmp_path / "native.json"
    path.write_text("{}")
    selected = replace(
        config, home_creator_native_config=str(path.resolve()), home_creator_native_exclusive=True
    )
    selected.validate()
    with pytest.raises(InvalidInputError):
        replace(config, home_creator_native_exclusive=True).validate()
    commands = {
        "api": ["api"],
        "frontend": ["frontend"],
        "worker": ["worker"],
        "ollama-cpu": ["cpu"],
        "ollama-managed-11453": ["gpu"],
        "xpra": ["xpra"],
    }
    assert service._defer_creator_competing_helpers(commands) == [
        "ollama-cpu",
        "ollama-managed-11453",
    ]
    assert set(commands) == {"api", "frontend", "worker", "xpra"}
    saved = []
    monkeypatch.setattr(service, "_configuration_snapshot", lambda: (config, "f" * 64))
    monkeypatch.setattr(service, "credential_profile", lambda *a: config.credential_profile)
    monkeypatch.setattr(service, "_atomic_configuration", lambda cfg, **kw: saved.append(cfg))
    monkeypatch.setattr(service, "manager_action", lambda *a, **k: pytest.fail("must not restart"))
    from potbot.models.native_owner_session import NativeOwnerConfig

    monkeypatch.setattr(NativeOwnerConfig, "read", lambda path: object())
    assert service.main(["home-creator-native", "--config", str(path), "--exclusive"]) == 0
    assert saved == [selected]


def test_verified_venv_launcher_both_signed_worker_and_api_branch(owned, monkeypatch):
    resolver, writer, publication, parent, identities, current, binary = owned
    base = identities[100]["binary"]
    for launcher, child, tick in ((250, 200, 1150), (350, 300, 1250)):
        identities[launcher] = {
            "pid": launcher,
            "creation_ticks": tick,
            "binary": str(binary.parent / "venv-python.exe"),
            "binary_sha256": "c" * 64,
        }
        parent[launcher] = 100
        parent[child] = launcher
    tails = {
        250: ["-m", "potbot.frontend_worker"],
        200: ["-m", "potbot.frontend_worker"],
        350: ["-m", "potbot.startup", "serve"],
        300: ["-m", "potbot.startup", "serve"],
    }
    monkeypatch.setattr(n, "_command_tail", lambda pid: tails[pid])
    monkeypatch.setattr(n.sys, "platform", "win32")
    pins = {
        role: {
            "launcher_binary": identities[launcher]["binary"],
            "launcher_sha256": "c" * 64,
            "child_binary": base,
            "child_sha256": "b" * 64,
            "args_sha256": n.content_hash(tails[launcher]),
        }
        for role, launcher in (("api", 350), ("frontend", 250))
    }
    publication = replace(publication, launch_pins=pins)
    for k, v in publication.readers().items():
        monkeypatch.setenv(k, v)
    writer = n.FrontendPublisher(publication)
    current["pid"] = 200
    assert writer.publish(400, binary, "a" * 64)
    current["pid"] = 300
    resolver = n.FrontendOwnerResolver.from_environment()
    assert resolver is not None and resolver(current["listeners"][0])
    for mutation in (
        "wrong_api_args",
        "wrong_worker_args",
        "launcher_birth",
        "foreign_image",
        "extra_ancestor",
        "child_image",
    ):
        saved = {pid: dict(obj) for pid, obj in identities.items()}
        old_parent = dict(parent)
        old_tails = {pid: list(tail) for pid, tail in tails.items()}
        if mutation == "wrong_api_args":
            tails[300].append("wrong")
        elif mutation == "wrong_worker_args":
            tails[250].append("wrong")
        elif mutation == "launcher_birth":
            identities[250]["creation_ticks"] += 1
        elif mutation == "foreign_image":
            identities[350]["binary_sha256"] = "d" * 64
        elif mutation == "extra_ancestor":
            parent[250] = 50
        else:
            identities[200]["binary_sha256"] = "d" * 64
        assert not resolver(current["listeners"][0]), mutation
        identities.clear()
        identities.update(saved)
        parent.clear()
        parent.update(old_parent)
        tails.clear()
        tails.update(old_tails)
    assert resolver(current["listeners"][0])
