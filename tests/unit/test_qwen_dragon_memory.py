"""Explicit exact Dragon Qwen desktop policy; all actual hard checks unchanged."""

from __future__ import annotations

import socket
from dataclasses import replace
from uuid import uuid4

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation import publisher_resident_guard as g
from potbot.evaluation.publisher_release_catalogue import load_bundled_creator_quality
from potbot.models import native_desktop_guard as d
from tests.unit.test_native_desktop_guard import FRONT, OWN, cold, resident, resolver


@pytest.fixture
def allowance(monkeypatch):
    monkeypatch.setattr(socket, "gethostname", lambda: "Dragon")
    monkeypatch.setattr(d.sys, "platform", "win32")
    profile = load_bundled_creator_quality()[0]["profile"]
    value = d.dragon_qwen_allowance(profile, True, resolver)
    assert value is not None and value.profile_sha256 == d.DRAGON_QWEN_PROFILE_SHA256
    return value


def test_exact_profile_host_opt_in_only(monkeypatch, allowance):
    profile = load_bundled_creator_quality()[0]["profile"]
    assert d.dragon_qwen_allowance(profile, False, None) is None
    with pytest.raises(InvalidInputError):
        d.dragon_qwen_allowance({}, True, resolver)
    with pytest.raises(InvalidInputError):
        d.dragon_qwen_allowance(profile, True, None)
    with pytest.raises(InvalidInputError):
        d.dragon_qwen_allowance(profile, 1, resolver)
    monkeypatch.setattr(socket, "gethostname", lambda: "NotDragon")
    with pytest.raises(InvalidInputError):
        d.dragon_qwen_allowance(profile, True, resolver)


def test_low_memory_uses_actual_observation_without_changing_default(monkeypatch, allowance):
    actual = replace(cold(), ram_available_bytes=14 * g.GIB, gpu_free_mib=4078)
    monkeypatch.setattr(g, "observe_host", lambda: actual)
    with pytest.raises(InvalidInputError):
        d.cold_admission(frontend_resolver=resolver)
    assert d.cold_admission(frontend_resolver=resolver, memory_allowance=allowance) is actual
    assert d.resource_snapshot(actual)["gpu_free_mib"] == 4078
    assert d.resource_snapshot(actual)["ram_available_bytes"] == 14 * g.GIB
    assert actual.listeners == (FRONT,)


def test_low_resident_memory_and_exact_owner(monkeypatch, allowance):
    actual = replace(resident(), ram_available_bytes=1 * g.GIB, gpu_free_mib=0)
    calls = []
    monkeypatch.setattr(g, "observe_host", lambda: actual)
    owner = g.Owner(123, 1, __import__("pathlib").Path("unused"), "a" * 64)
    monkeypatch.setattr(g.Owner, "verify", lambda self: calls.append(self.pid))
    with pytest.raises(InvalidInputError):
        d.resident_admission(owner, frozenset({11, 22}), frontend_resolver=resolver)
    calls.clear()
    assert (
        d.resident_admission(
            owner, frozenset({11, 22}), frontend_resolver=resolver, memory_allowance=allowance
        )
        is actual
    )
    assert calls == [123, 123] and actual.listeners == (FRONT, OWN)


@pytest.mark.parametrize(
    "changes",
    [
        {"ram_available_bytes": -1},
        {"gpu_free_mib": -1},
        {"c_available_bytes": 10 * g.GIB},
        {"z_available_bytes": 0},
        {"gpu_temp_c": 78.0},
        {"gpu_util_percent": 85.0},
        {"gpu_uuid_sha256": "f" * 64},
        {"driver_version": "different"},
        {"listeners": (FRONT, g.Listener("127.0.0.1", 11453, 22))},
        {"listeners": (g.Listener("0.0.0.0", 3100, 11),)},
        {"model_process_pids": frozenset({22})},
    ],
)
def test_memory_opt_in_cannot_waive_hard_controls(monkeypatch, allowance, changes):
    actual = replace(cold(), ram_available_bytes=0, gpu_free_mib=0)
    actual = replace(actual, **changes)
    monkeypatch.setattr(g, "observe_host", lambda: actual)
    with pytest.raises(InvalidInputError):
        d.cold_admission(frontend_resolver=resolver, memory_allowance=allowance)


def test_resident_new_compute_owner_still_rejected(monkeypatch, allowance):
    from pathlib import Path

    actual = replace(
        resident(),
        ram_available_bytes=0,
        gpu_free_mib=0,
        gpu_compute_pids=frozenset({11, 22, 123, 456}),
    )
    monkeypatch.setattr(g, "observe_host", lambda: actual)
    monkeypatch.setattr(g.Owner, "verify", lambda self: None)
    with pytest.raises(InvalidInputError):
        d.resident_admission(
            g.Owner(123, 1, Path("unused"), "a" * 64),
            frozenset({11, 22}),
            frontend_resolver=resolver,
            memory_allowance=allowance,
        )


def test_explicit_persistent_service_flag_no_restart(monkeypatch, tmp_path):
    from potbot import service
    from potbot.models.native_owner_session import NativeOwnerConfig

    monkeypatch.setattr(socket, "gethostname", lambda: "Dragon")
    monkeypatch.setattr(service.sys, "platform", "win32")
    base = service.ServiceConfig(
        str(uuid4()), str(uuid4()), str(tmp_path / "policy.json"), frontend_enabled=True
    )
    config = tmp_path / "native.json"
    config.write_text("{}")
    expected = replace(
        base,
        home_creator_native_config=str(config.resolve()),
        home_creator_native_exclusive=True,
        home_creator_native_qwen_dragon_memory_pressure=True,
    )
    expected.validate()
    assert base.home_creator_native_qwen_dragon_memory_pressure is False
    for bad in (
        replace(expected, home_creator_native_exclusive=False),
        replace(expected, frontend_enabled=False),
        replace(expected, home_creator_native_config=None),
    ):
        with pytest.raises(InvalidInputError):
            bad.validate()
    saved = []
    monkeypatch.setattr(service, "_configuration_snapshot", lambda: (base, "f" * 64))
    monkeypatch.setattr(service, "credential_profile", lambda *a: base.credential_profile)
    monkeypatch.setattr(service, "_atomic_configuration", lambda config, **kw: saved.append(config))
    monkeypatch.setattr(service, "manager_action", lambda *a, **k: pytest.fail("must not restart"))
    monkeypatch.setattr(NativeOwnerConfig, "read", lambda path: object())
    assert (
        service.main(
            [
                "home-creator-native",
                "--config",
                str(config),
                "--exclusive",
                "--allow-qwen-dragon-memory-pressure",
            ]
        )
        == 0
    )
    assert saved == [expected]
    monkeypatch.setattr(socket, "gethostname", lambda: "OtherHost")
    with pytest.raises(InvalidInputError):
        expected.validate()
