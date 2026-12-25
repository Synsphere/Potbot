"""Transient host observations for pinned local CPU and GPU benchmarks.

A resident allocation is reported by Ollama. The optional RSS high-water mark
comes from the OS for the verified runner's lifetime, including earlier work.
Neither reading measures simultaneous memory use across the host or device.
"""

from __future__ import annotations

import ctypes
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError, ScopeDeniedError
from potbot.evaluation.agentic_ollama_measurements import OllamaDeploymentSample
from potbot.evaluation.agentic_ollama_process import (
    finish_ollama_process_memory,
    snapshot_ollama_process,
)
from potbot.models.ollama_runner import DEFAULT_OLLAMA_RUNNER, LocalOllamaRunner

MIB = 1024**2


class ProbeDeferred(ScopeDeniedError):
    """Only raised before a prompt is dispatched. No quality or quota charge."""


def available_ram_bytes() -> int | None:
    """Available physical memory. Unsupported or failed readings stay unknown."""
    try:
        if sys.platform == "win32":

            class MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("length", ctypes.c_uint32),
                    ("load", ctypes.c_uint32),
                    ("total", ctypes.c_uint64),
                    ("available", ctypes.c_uint64),
                    ("unused", ctypes.c_uint64 * 5),
                ]

            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            query = ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx
            query.argtypes = [ctypes.POINTER(MemoryStatus)]
            query.restype = ctypes.c_int
            if query(ctypes.byref(status)) and 0 < status.total >= status.available:
                return int(status.available)
        elif sys.platform.startswith("linux"):
            data = Path("/proc/meminfo").read_text(encoding="ascii")
            match = re.search(r"^MemAvailable:\s+(\d+) kB$", data, re.MULTILINE)
            if match:
                return int(match[1]) * 1024
    except (OSError, ValueError, AttributeError):
        pass
    return None


@dataclass(frozen=True)
class Capacity:
    """One pre-claim snapshot. Never assume other models can be evicted."""

    spare_bytes: int | None
    resident: frozenset[tuple[str, str]] = frozenset()

    def hold(self, name: str, revision: str, cold_bytes: int | None) -> str | None:
        if self.spare_bytes is None:
            return "ram_unknown"
        required = 0 if (name, revision) in self.resident else cold_bytes
        if required is None or required > self.spare_bytes:
            return "ram_reserve"
        return None


def spare_ram(reserve_mib: int) -> int | None:
    available = available_ram_bytes()
    return None if available is None else available - reserve_mib * MIB


class RunnerObservation:
    """Discard all process identities and model paths at the point of use."""

    def __init__(
        self, revision: str, measure: bool, runner: LocalOllamaRunner = DEFAULT_OLLAMA_RUNNER
    ):
        self.revision = revision
        self.runner = runner
        self.before = snapshot_ollama_process(runner.origin) if measure else None
        self.sample: OllamaDeploymentSample | None = None

    def observe(self, deployment: dict[str, Any], _preloaded: bool) -> None:
        sample = OllamaDeploymentSample.from_dict(deployment)
        if (
            self.sample is not None
            or sample.manifest_revision != "sha256:" + self.revision
            or (self.runner.device == "cpu" and sample.loaded_model_vram_bytes != 0)
            or (
                self.runner.device == "gpu"
                and (
                    sample.loaded_model_vram_bytes is None
                    or sample.loaded_model_size_bytes is None
                    or not 0 < sample.loaded_model_vram_bytes <= sample.loaded_model_size_bytes
                )
            )
        ):
            raise InvalidInputError("Invalid benchmark deployment identity")
        self.sample = sample

    def readings(self) -> tuple[int | None, int | None]:
        if self.sample is None:
            return None, None
        process = (
            finish_ollama_process_memory(self.runner.origin, self.revision, self.before)
            if self.before is not None
            else None
        )
        return self.sample.loaded_model_size_bytes, process.peak_rss_bytes if process else None
