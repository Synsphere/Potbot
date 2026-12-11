"""Preserve host settings while removing WSL's implicit half-RAM ceiling."""

from __future__ import annotations

import codecs
import ctypes
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError, StateMismatchError
from potbot.wsl_kernel_activation import _CONFIG_LIMIT, _SECTION, _read_local, _replace_local

if TYPE_CHECKING:
    from potbot.syn_release.host import WslOperatorHost

_MEMORY_KEY = re.compile(r"^[ \t]*memory[ \t]*=([^\r\n]*)", re.IGNORECASE | re.MULTILINE)
_SIZE = re.compile(r"([1-9][0-9]*)[ \t]*(B|KB|MB|GB)?[ \t]*(?:[;#].*)?", re.IGNORECASE)
_MIB = 1024**2


def configured_memory(raw: bytes | None, physical_bytes: int) -> tuple[bytes, int, bool]:
    """Add a physical-RAM maximum only when the user has no explicit maximum.

    This is a dynamic ceiling, not a reservation or an inference memory budget.
    Caller-selected kernel, networking, swap, comments, BOM and newlines survive.
    """
    if type(physical_bytes) is not int or not 1024 * _MIB <= physical_bytes <= 1024**5:
        raise InvalidInputError("Physical RAM measurement is outside its supported bound")
    previous = raw or b""
    if len(previous) > _CONFIG_LIMIT:
        raise InvalidInputError("WSL configuration exceeds its byte bound")
    try:
        text = previous.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise InvalidInputError("WSL configuration requires UTF-8") from error
    if "\x00" in text or re.search(r"\r(?!\n)", text):
        raise InvalidInputError("WSL configuration uses unsupported line separators")
    sections = list(_SECTION.finditer(text))
    if len(sections) != len(re.findall(r"^[ \t]*\[", text, re.MULTILINE)):
        raise StateMismatchError("WSL configuration has an ambiguous section header")
    selected = [section for section in sections if section[1].strip().casefold() == "wsl2"]
    if len(selected) > 1:
        raise StateMismatchError("WSL configuration has more than one wsl2 section")
    newline = "\r\n" if not text or "\r\n" in text else "\n"
    ceiling_mib = physical_bytes // _MIB
    assignment = f"memory={ceiling_mib}MB{newline}"
    if selected:
        section = selected[0]
        end = next((item.start() for item in sections if item.start() > section.start()), len(text))
        matches = list(_MEMORY_KEY.finditer(text, section.end(), end))
        if len(matches) > 1:
            raise StateMismatchError("WSL configuration has duplicate memory limits")
        if matches:
            parsed = _SIZE.fullmatch(matches[0][1].strip())
            if parsed is None:
                raise InvalidInputError("Existing WSL memory limit is invalid")
            unit = (parsed[2] or "B").upper()
            explicit = int(parsed[1]) * {"B": 1, "KB": 1024, "MB": _MIB, "GB": 1024**3}[unit]
            return previous, explicit, False
        insertion = ("" if section[0].endswith("\n") else newline) + assignment
        updated = text[: section.end()] + insertion + text[section.end() :]
    else:
        boundary = "" if not text or text.endswith("\n") else newline
        updated = text + boundary + "[wsl2]" + newline + assignment
    result = (codecs.BOM_UTF8 if previous.startswith(codecs.BOM_UTF8) else b"") + updated.encode()
    if len(result) > _CONFIG_LIMIT:
        raise InvalidInputError("Staged WSL configuration exceeds its byte bound")
    return result, ceiling_mib * _MIB, True


def physical_memory_bytes() -> int:
    if sys.platform != "win32":
        raise CapabilityUnavailableError("WSL host-memory discovery requires Windows")

    class MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("length", ctypes.c_uint32),
            ("load", ctypes.c_uint32),
            *[
                (name, ctypes.c_uint64)
                for name in (
                    "total_physical",
                    "available_physical",
                    "total_pagefile",
                    "available_pagefile",
                    "total_virtual",
                    "available_virtual",
                    "available_extended_virtual",
                )
            ],
        ]

    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    library = ctypes.WinDLL("kernel32", use_last_error=True)
    query = library.GlobalMemoryStatusEx
    query.argtypes = [ctypes.POINTER(MemoryStatus)]
    query.restype = ctypes.c_int
    if not query(ctypes.byref(status)):
        raise CapabilityUnavailableError("Windows physical RAM could not be measured")
    return int(status.total_physical)


def prepare_windows_wsl_memory(
    manager: WslOperatorHost,
    *,
    config: Path | None = None,
    receipt: Path | None = None,
    physical_bytes: int | None = None,
) -> dict[str, Any]:
    """Prepare first-start defaults without terminating an existing WSL workload."""
    from potbot.syn_release.host import run_host

    target = config if config is not None else Path.home() / ".wslconfig"
    host_bytes = physical_memory_bytes() if physical_bytes is None else physical_bytes
    before = _read_local(target)
    after, ceiling, added = configured_memory(before, host_bytes)
    # A kernel transaction owns the exact configuration bytes. Defer changes
    # while it exists rather than invalidating its independently verified rollback.
    kernel_transaction = manager.root / "wsl-kernel" / "change.json"
    deferred = added and kernel_transaction.exists()
    active = run_host([manager.wsl, "--list", "--running", "--quiet"])
    running = sorted({line.strip() for line in active.splitlines() if line.strip()})
    if added and not deferred:
        _replace_local(target, before=before, after=after)
    retained = before if deferred else after
    result = {
        "profile": "potbot.wsl-memory-default/1",
        "physical_bytes": host_bytes,
        "configured_ceiling_bytes": None if deferred else ceiling,
        "default_added": added and not deferred,
        "explicit_limit_preserved": not added,
        "configuration_sha256": None if retained is None else hashlib.sha256(retained).hexdigest(),
        "activation": "kernel_transaction_pending"
        if deferred
        else (
            "restart_pending"
            if added and running
            else "next_vm_start"
            if added
            else "existing_setting"
        ),
        "running_distributions": running,
        "runtime_memory_verified": False,
        "shutdown_dispatched": False,
    }
    if receipt is not None:
        if receipt.parent.resolve() != receipt.parent:
            raise StateMismatchError("WSL memory receipt directory is redirected")
        receipt.parent.mkdir(parents=True, exist_ok=True)
        payload = (json.dumps(result, sort_keys=True, indent=2) + "\n").encode()
        _replace_local(receipt, before=_read_local(receipt), after=payload)
    return result
