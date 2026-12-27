"""Synthetic metadata tests; never open a browser, display or network connection."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "qualify_native_owner_xpra.py"
spec = importlib.util.spec_from_file_location("qualify_native_owner_xpra", SCRIPT)
assert spec is not None and spec.loader is not None
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)

BASE = (2, {"Seccomp": "2"}, (1, 2, 3))
GOOD = (3, {"Seccomp": "2", "NoNewPrivs": "1", "CapEff": "00000000"}, (4, 5, 6))


def test_empty_or_ambiguous_baseline_fails() -> None:
    assert fixture.all_renderer_checks([], [GOOD]) == (False, False, False)
    assert fixture.all_renderer_checks([BASE, BASE], [GOOD]) == (False, False, False)
    assert fixture.all_renderer_checks([BASE], []) == (False, False, False)


def test_all_renderers_pass() -> None:
    assert fixture.all_renderer_checks([BASE], [GOOD, GOOD]) == (True, True, True)


@pytest.mark.parametrize(
    ("bad", "expected"),
    [
        ((3, GOOD[1], (1, 5, 6)), (False, True, True)),
        ((2, GOOD[1], GOOD[2]), (True, False, True)),
        ((3, {**GOOD[1], "NoNewPrivs": "0"}, GOOD[2]), (True, False, True)),
        ((3, {**GOOD[1], "CapEff": "1"}, GOOD[2]), (True, True, False)),
        ((3, {**GOOD[1], "CapEff": "nothex"}, GOOD[2]), (True, True, False)),
    ],
)
def test_one_unsafe_renderer_prevents_qualification(bad, expected) -> None:
    assert fixture.all_renderer_checks([BASE], [GOOD, bad]) == expected
