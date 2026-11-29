"""Shared ownership and retirement checks for native systemd units."""

from __future__ import annotations

import re
from pathlib import Path

from potbot.domain.errors import StateMismatchError


def empty_cgroup(unit: dict[str, str], unit_name: str, *, kind: str) -> None:
    prefix = {"effect": "potbot-rw-", "application": "potbot-ra-"}.get(kind)
    if (
        prefix is None
        or re.fullmatch(re.escape(prefix) + r"[0-9a-f]{32}\.service", unit_name) is None
    ):
        raise StateMismatchError("Native work has no unique controller-owned cgroup")
    group = unit.get("ControlGroup")
    expected = "/system.slice/" + unit_name
    if group not in {"", expected}:
        raise StateMismatchError("Native cgroup differs from its owned systemd unit")
    # PID 1 may retire a fast empty group before readback. Its explicitly
    # selected slice and descendant population remain independently checked.
    path = Path("/sys/fs/cgroup") / expected.removeprefix("/")
    if path.exists():
        if path.resolve() != path:
            raise StateMismatchError("Native cgroup still contains processes")
        try:
            processes = (path / "cgroup.procs").read_text().strip()
            events = dict(row.split() for row in (path / "cgroup.events").read_text().splitlines())
        except FileNotFoundError:
            if path.exists():
                raise StateMismatchError("Native cgroup retirement was not confirmed") from None
        else:
            if processes or events.get("populated") != "0":
                raise StateMismatchError("Native cgroup still contains processes")
