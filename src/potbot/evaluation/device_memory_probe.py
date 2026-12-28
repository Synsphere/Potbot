"""Opt-in whole-device NVIDIA memory sampling; never model-attributed VRAM."""

from __future__ import annotations

import shutil
import subprocess
import threading
from collections.abc import Callable


def nvidia_snapshot(executable: str | None = None) -> dict[str, int] | None:
    executable = executable or shutil.which("nvidia-smi")
    if executable is None:
        return None
    try:
        result = subprocess.run(
            [executable, "--query-gpu=index,memory.used", "--format=csv,noheader,nounits"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=True,
        )
        if len(result.stdout) > 4096:
            return None
        rows = {}
        for line in result.stdout.decode("ascii").splitlines():
            index, used = (v.strip() for v in line.split(","))
            if not index.isdigit() or not used.isdigit() or index in rows:
                return None
            rows[index] = int(used) * 1024**2
        return rows or None
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError):
        return None


def measure_device(generate: Callable, snapshot=nvidia_snapshot):
    """Sample before/during/after one call, with explicit availability and scope.

    Device memory includes unrelated processes, and polling misses short peaks.
    Failure to obtain telemetry must not trigger an inference retry.
    """
    stop = threading.Event()
    samples = []

    def capture():
        try:
            value = snapshot()
        except Exception:
            value = None
        if value and all(
            isinstance(k, str) and type(v) is int and v >= 0 for k, v in value.items()
        ):
            samples.append(dict(value))

    capture()
    baseline = samples[0].copy() if samples else {}

    def poll():
        while not stop.wait(0.25):
            capture()

    worker = threading.Thread(target=poll, daemon=True)
    worker.start()
    try:
        result = generate()
    finally:
        stop.set()
        worker.join()  # production snapshot has a two-second subprocess timeout
        capture()
    ids = sorted({k for s in samples for k in s})
    return result, {
        "schema": "potbot-device-vram-sample/1",
        "scope": "whole NVIDIA device, not model-attributed",
        "reported_snapshots": len(samples),
        "interval_seconds_requested": 0.25,
        "devices": {
            k: {
                "baseline_bytes": baseline.get(k),
                "maximum_observed_bytes": max(s[k] for s in samples if k in s),
                "reported": sum(k in s for s in samples),
            }
            for k in ids
        },
    }
