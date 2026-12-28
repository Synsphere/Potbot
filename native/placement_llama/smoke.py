"""Operator-only bounded smoke harness for a distinct, unqualified CPU runtime.

Default is preflight only. Execution explicitly requires a reserved exclusive
benchmark lane, creates a new receipt directory, and never replays a send.
No live Potbot configuration, model files, or other processes are modified.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import json
import os
import queue
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

MIN_COLD_GIB = 14.5  # 12 GiB free reserve + conservative unmeasured 2.5 GiB model allocation
MIN_RESIDENT_GIB = 12.0
MIN_C_GIB = 10.0
MIN_Z_GIB = 0.3
PORTS = (11434, 11439, 11441, 11451, 11453, 11455, 11457)
WORKER = Path(__file__).with_name("worker.py")
MAX_RESPONSE = 1024 * 1024


class MemoryStatus(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
        (name, ctypes.c_ulonglong)
        for name in (
            "total",
            "available",
            "total_page",
            "available_page",
            "total_virtual",
            "available_virtual",
            "available_extended",
        )
    ]


class ProcessMemory(ctypes.Structure):
    _fields_ = [("cb", ctypes.c_ulong), ("page_faults", ctypes.c_ulong)] + [
        (name, ctypes.c_size_t)
        for name in (
            "peak_working_set",
            "working_set",
            "quota_peak_paged",
            "quota_paged",
            "quota_peak_nonpaged",
            "quota_nonpaged",
            "pagefile",
            "peak_pagefile",
            "private_usage",
        )
    ]


def free_ram() -> float:
    memory = MemoryStatus()
    memory.length = ctypes.sizeof(memory)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
        raise RuntimeError("memory_observation_failed")
    return memory.available / 2**30


def process_memory(process: subprocess.Popen[bytes]) -> dict[str, int]:
    counters = ProcessMemory()
    counters.cb = ctypes.sizeof(counters)
    fn = ctypes.windll.psapi.GetProcessMemoryInfo
    fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(ProcessMemory), ctypes.c_ulong]
    fn.restype = ctypes.c_int
    if not fn(
        int(process._handle), ctypes.byref(counters), counters.cb
    ):  # Windows Popen own handle
        raise RuntimeError("child_memory_observation_failed")
    return {
        "working_set_bytes": counters.working_set,
        "private_commit_bytes": counters.private_usage,
    }


def listening_ports() -> set[int]:
    binary = Path(os.environ["SystemRoot"]) / "System32" / "netstat.exe"
    result = subprocess.run(
        [str(binary), "-ano", "-p", "TCP"],
        check=True,
        capture_output=True,
        text=True,
        timeout=5,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    ports = set()
    # We only accept an inventory that actually contains parseable TCP rows.
    saw_tcp = False
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) != 5 or fields[0].upper() != "TCP":
            continue
        saw_tcp = True
        if fields[3].upper() == "LISTENING":
            ports.add(int(fields[1].rsplit(":", 1)[-1]))
    if not saw_tcp:
        raise RuntimeError("listener_inventory_unverified")
    return ports


def model_residents() -> dict[str, int | str]:
    result: dict[str, int | str] = {}
    try:
        listening = listening_ports()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return {str(port): "unknown" for port in PORTS}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for port in PORTS:
        if port not in listening:
            result[str(port)] = "not_listening"
            continue
        try:
            with opener.open(f"http://127.0.0.1:{port}/api/ps", timeout=2) as reply:
                models = json.loads(reply.read(65536)).get("models")
            if type(models) is not list:
                raise RuntimeError("invalid_inventory")
            result[str(port)] = len(models)
        except (urllib.error.URLError, OSError, ValueError, RuntimeError):
            # A listener with no valid reply is not proof the port is idle.
            result[str(port)] = "unknown"
    return result


def gpu_pids() -> set[int]:
    # No NVIDIA library is loaded into the CPU inference child.
    binary = Path(os.environ["SystemRoot"]) / "System32" / "nvidia-smi.exe"
    result = subprocess.run(
        [str(binary), "--query-compute-apps=pid", "--format=csv,noheader,nounits"],
        check=True,
        capture_output=True,
        text=True,
        timeout=5,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return {int(line.strip()) for line in result.stdout.splitlines() if line.strip().isdigit()}


def gpu_compute_names(pids: set[int]) -> dict[str, str]:
    if not pids:
        return {}
    # Exact numeric PIDs only; no commandline or personal content read.
    script = (
        "Get-Process -Id "
        + ",".join(str(p) for p in sorted(pids))
        + " -ErrorAction SilentlyContinue | Select-Object Id,ProcessName | ConvertTo-Json -Compress"
    )
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run(
        [str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        check=True,
        timeout=8,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    data = json.loads(result.stdout or "[]")
    rows = [data] if isinstance(data, dict) else data
    return {str(row["Id"]): row["ProcessName"] for row in rows}


def preflight() -> dict[str, Any]:
    ram = free_ram()
    disks = {key: shutil.disk_usage(key + ":\\").free / 2**30 for key in ("C", "Z")}
    resident = model_residents()
    pids = gpu_pids()
    names = gpu_compute_names(pids)
    # WDDM includes desktop compositors and browsers. Unknown GPU processes
    # or inference-looking processes fence this smoke. Operator must also
    # confirm exclusive benchmark scheduling outside this read-only inventory.
    allowed = {
        "brave",
        "ChatGPT",
        "ShellExperienceHost",
        "codex-computer-use-swift",
        "Cortana",
        "EOSOverlayRenderer-Win64-Shipping",
        "EpicGamesLauncher",
        "EpicWebHelper",
        "explorer",
        "Microsoft.Media.Player",
        "msedgewebview2",
        "MuseHub",
        "NVIDIA Overlay",
        "PhoneExperienceHost",
        "SearchApp",
        "SystemSettings",
        "TextInputHost",
    }
    blockers = []
    if ram < MIN_COLD_GIB:
        blockers.append("cold_ram_floor")
    if disks["C"] < MIN_C_GIB or disks["Z"] < MIN_Z_GIB:
        blockers.append("disk_floor")
    if any(v not in (0, "not_listening") for v in resident.values()):
        blockers.append("local_model_resident_or_unknown")
    if set(names) != {str(p) for p in pids} or any(n not in allowed for n in names.values()):
        blockers.append("unknown_gpu_workload")
    return {
        "physical_free_gib": ram,
        "disk_free_gib": disks,
        "resident_counts": resident,
        "gpu_process_names": names,
        "blockers": blockers,
        "timestamp": time.time(),
    }


class Smoke:
    def __init__(self, receipt: Path, manifest: Path):
        self.receipt = receipt
        self.manifest = manifest
        self.events: list[dict[str, Any]] = []
        self.worker: subprocess.Popen[bytes] | None = None

    def save(self, event: str, **detail: Any) -> None:
        self.events.append({"event": event, "timestamp": time.time(), **detail})
        temp = self.receipt / "receipt.tmp"
        with temp.open("w", encoding="utf-8") as file:
            json.dump(self.events, file, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, self.receipt / "receipt.json")

    def dispatch(
        self, op: str, method: str, path: str, body: dict[str, Any] | None, seconds: float
    ) -> dict[str, Any]:
        assert self.worker is not None and self.worker.stdin and self.worker.stdout
        assert not any(e.get("operation") == op and e["event"] == "dispatch" for e in self.events)
        correlation = secrets.token_hex(16)
        frame = (
            json.dumps(
                {
                    "id": correlation,
                    "method": method,
                    "path": path,
                    "payload": base64.b64encode(json.dumps(body).encode()).decode()
                    if body is not None
                    else "",
                },
                separators=(",", ":"),
            ).encode()
            + b"\n"
        )
        self.save("dispatch", operation=op, correlation=correlation)
        replies: queue.Queue[object] = queue.Queue(maxsize=1)

        def send() -> None:
            try:
                self.worker.stdin.write(frame)
                self.worker.stdin.flush()
                replies.put(self.worker.stdout.readline(MAX_RESPONSE + 1))
            except BaseException as error:
                replies.put(error)

        threading.Thread(target=send, daemon=True).start()
        deadline = time.monotonic() + seconds
        minimum = float("inf")
        while True:
            free = free_ram()
            minimum = min(minimum, free)
            if free < MIN_RESIDENT_GIB or time.monotonic() >= deadline:
                raise RuntimeError(f"{op}_resource_or_deadline_uncertain")
            try:
                raw = replies.get(timeout=0.2)
                break
            except queue.Empty:
                if self.worker.poll() is not None:
                    raise RuntimeError(f"{op}_child_exit_uncertain") from None
        if not isinstance(raw, bytes) or len(raw) > MAX_RESPONSE or not raw.endswith(b"\n"):
            raise RuntimeError(f"{op}_response_uncertain")
        envelope = json.loads(raw)
        if (
            set(envelope) != {"id", "result"}
            or envelope["id"] != correlation
            or not isinstance(envelope["result"], dict)
        ):
            raise RuntimeError(f"{op}_correlation_uncertain")
        result = envelope["result"]
        self.save(
            "result",
            operation=op,
            correlation=correlation,
            minimum_free_gib=minimum,
            child_memory=process_memory(self.worker),
            result=result,
        )
        return result

    def run(self) -> None:
        initial = preflight()
        self.save("preflight", **initial)
        if initial["blockers"]:
            return
        manifest = json.loads(self.manifest.read_text(encoding="utf-8"))
        # Explicitly limited to one small, exact CPU artifact and conservative
        # context/thread budget; full configured qualification is separate.
        if (
            manifest["profile"]
            not in (
                "private-llamacpp-b12977-cpu-v1",
                "private-llamacpp-b12977-cpu-qwen35-nonthinking-v2",
            )
            or (
                manifest["profile"] == "private-llamacpp-b12977-cpu-qwen35-nonthinking-v2"
                and manifest["gguf_sha256"]
                != "889ea3b9143cdc32146c7d530ce5f3d452ec18069086f6f4167ce9ae72a9691f"
            )
            or Path(manifest["gguf"]).stat().st_size > 2**30
            or manifest["context"] > 2048
            or manifest["threads"] > 2
        ):
            self.save("blocked", reason="smoke_profile_limits")
            return
        self.save(
            "profile",
            manifest_sha256=hashlib.sha256(self.manifest.read_bytes()).hexdigest(),
            model_sha256=manifest["gguf_sha256"],
            bridge_sha256=manifest["bridge_sha256"],
            runtime_sha256={k: v["sha256"] for k, v in manifest["dlls"].items()},
            context=manifest["context"],
            threads=manifest["threads"],
            seed=manifest["seed"],
        )
        system = os.environ["SystemRoot"]
        environment = {
            "SystemRoot": system,
            "WINDIR": system,
            "PATH": str(Path(system) / "System32"),
        }
        self.worker = subprocess.Popen(
            [sys._base_executable, "-B", str(WORKER), str(self.manifest)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=environment,
            close_fds=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            version = self.dispatch("version", "GET", "/api/version", None, 10)
            inventory = self.dispatch("inventory", "GET", "/api/tags", None, 10)
            empty = self.dispatch("cold", "GET", "/api/ps", None, 10)
            if (
                version != {"version": manifest["profile"]}
                or empty != {"models": []}
                or len(inventory.get("models", [])) != 1
                or inventory["models"][0].get("digest") != manifest["gguf_sha256"]
            ):
                raise RuntimeError("identity_or_cold_placement_unverified")
            baseline = process_memory(self.worker)
            fresh = preflight()
            self.save("before_load", **fresh)
            if fresh["blockers"]:
                return
            model = manifest["name"]
            options = {
                "num_ctx": manifest["context"],
                "num_thread": manifest["threads"],
                "num_gpu": 0,
            }
            body = {
                "model": model,
                "messages": [],
                "stream": False,
                "keep_alive": "60s",
                "options": options,
            }
            load = self.dispatch("load", "POST", "/api/chat", body, 120)
            resident = self.dispatch("loaded_metadata", "GET", "/api/ps", None, 10)
            rows = resident.get("models", [])
            loaded = process_memory(self.worker)
            if (
                load.get("done_reason") != "load"
                or len(rows) != 1
                or rows[0].get("digest") != manifest["gguf_sha256"]
                or rows[0].get("size", 0) <= 0
                or rows[0].get("size_vram") != 0
                or loaded["working_set_bytes"] <= baseline["working_set_bytes"]
                or self.worker.pid in gpu_pids()
            ):
                raise RuntimeError("physical_or_logical_load_unverified")
            generation = {
                **body,
                "messages": [{"role": "user", "content": "Reply with exactly the word OK."}],
                "think": False,
                "options": {
                    **options,
                    "temperature": 0.0,
                    "seed": manifest["seed"],
                    "num_predict": 16,
                },
            }
            generated = self.dispatch("generation", "POST", "/api/chat", generation, 90)
            matched = (
                generated.get("message", {}).get("content", "").strip() == "OK"
                and generated.get("done_reason") == "stop"
            )
            unload = self.dispatch(
                "unload",
                "POST",
                "/api/chat",
                {"model": model, "messages": [], "stream": False, "keep_alive": 0},
                30,
            )
            empty = self.dispatch("unloaded_metadata", "GET", "/api/ps", None, 10)
            released = process_memory(self.worker)
            self.save(
                "lifecycle_observation",
                baseline=baseline,
                loaded=loaded,
                released=released,
                physical_release_observed=(
                    released["working_set_bytes"] < loaded["working_set_bytes"]
                ),
                logical_unload_verified=(
                    unload.get("done_reason") == "unload" and empty == {"models": []}
                ),
                exact_answer_matched=matched,
                qualification=False,
            )
        except BaseException as error:
            self.save("uncertain", error=type(error).__name__, reason=str(error))
        finally:
            # This is only the single owned smoke child. No replay; if an
            # operation timed out, its durable receipt stays uncertain.
            if self.worker.poll() is None:
                self.worker.terminate()
                self.worker.wait(timeout=10)
            self.save(
                "child_exited", returncode=self.worker.returncode, physical_free_gib=free_ram()
            )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("receipt_directory", type=Path)
    parser.add_argument("--execute-reserved-lane", action="store_true")
    args = parser.parse_args()
    if sys.platform != "win32":
        raise SystemExit("Windows-only preflight")
    args.receipt_directory.mkdir(parents=False, exist_ok=False)
    smoke = Smoke(args.receipt_directory, args.manifest.resolve(strict=True))
    if args.execute_reserved_lane:
        smoke.run()
    else:
        smoke.save("preflight_only", **preflight())


if __name__ == "__main__":
    main()
