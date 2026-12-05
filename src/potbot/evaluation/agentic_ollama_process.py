"""Same-host Ollama runner observations for frozen, opt-in benchmarks."""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from potbot.domain.errors import InvalidInputError
from potbot.domain.serialization import content_hash

if TYPE_CHECKING:
    from potbot.evaluation.agentic_model_bench import ModelTarget

PROCESS_PROFILE_KEY = "ollama_process_memory"
_WINDOWS = "windows-peak-working-set/v1"
_LINUX = "linux-vmhwm/v1"
_METHODS = {_WINDOWS, _LINUX}
_SHA256 = re.compile(r"[a-f0-9]{64}")
_BLOB = re.compile(r"sha256-([a-f0-9]{64})")
_MAX_BYTES = 2**53 - 1
_PROBE_TIMEOUT = 12

_WINDOWS_PROBE = r"""
function Read-OllamaProcess([int]$Port, [bool]$WithRunner) {
    $ErrorActionPreference = 'Stop'
    $listeners = @(Get-NetTCPConnection -LocalAddress '127.0.0.1' -LocalPort $Port -State Listen)
    if ($listeners.Count -ne 1) { return }
    $serverPid = [int]$listeners[0].OwningProcess
    $server = Get-CimInstance Win32_Process -Filter "ProcessId=$serverPid"
    if ($server.Name -ine 'ollama.exe' -or -not $server.CreationDate) { return }
    $answer = @{server_pid=$serverPid; server_birth=[string]$server.CreationDate.ToUniversalTime().Ticks}
    if ($WithRunner) {
        $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$serverPid" |
            Where-Object {
                $_.Name -ieq 'llama-server.exe' -or
                ($_.Name -ieq 'ollama.exe' -and $_.CommandLine -match '(?:^|\s)runner(?:\s|$)')
            })
        if ($children.Count -ne 1) { return }
        $child = $children[0]
        $matched = [regex]::Matches($child.CommandLine, '(?:^|\s)(?:--model|-m)\s+(?:"([^"]+)"|([^\s"]+))')
        if ($matched.Count -ne 1 -or -not $child.CreationDate) { return }
        $runnerPid = [int]$child.ProcessId
        $sample = Get-Process -Id $runnerPid
        $peak = $sample.PeakWorkingSet64
        $after = Get-CimInstance Win32_Process -Filter "ProcessId=$runnerPid"
        if ($after.CreationDate -ne $child.CreationDate -or $after.ParentProcessId -ne $serverPid) { return }
        $answer.runner_pid = $runnerPid
        $answer.runner_birth = [string]$child.CreationDate.ToUniversalTime().Ticks
        $answer.model_path = $matched[0].Groups[1].Value + $matched[0].Groups[2].Value
        $answer.peak_rss_bytes = $peak
    }
    $answer | ConvertTo-Json -Compress
}
"""


def process_memory_profile() -> dict[str, Any]:
    return {
        "schema": "potbot.ollama-process-memory-profile/1",
        "scope": "sole local model runner, lifetime peak observed after generation",
        "methods": sorted(_METHODS),
    }


def validate_process_memory_targets(models: list[ModelTarget]) -> None:
    native = [model for model in models if model.backend == "loopback_ollama_v1"]
    if (
        not native
        or any(not m.base_url or urlsplit(m.base_url).hostname != "127.0.0.1" for m in native)
        or any(m.backend not in {"loopback_ollama_v1", "deterministic"} for m in models)
    ):
        raise InvalidInputError("Process memory requires explicitly local IPv4 Ollama targets")


@dataclass(frozen=True, slots=True)
class OllamaProcessMemory:
    method: str
    listener_sha256: str
    runner_sha256: str
    model_layer_sha256: str
    peak_rss_bytes: int

    def __post_init__(self) -> None:
        if (
            not isinstance(self.method, str)
            or self.method not in _METHODS
            or any(
                not isinstance(value, str) or _SHA256.fullmatch(value) is None
                for value in (self.listener_sha256, self.runner_sha256, self.model_layer_sha256)
            )
            or self.listener_sha256 == self.runner_sha256
            or not _valid_peak(self.peak_rss_bytes)
        ):
            raise InvalidInputError("Invalid Ollama process memory evidence")


@dataclass(frozen=True, slots=True)
class ProcessSnapshot:
    method: str
    listener_sha256: str
    runner_sha256: str | None = None
    model_path: str | None = None
    peak_rss_bytes: int | None = None


def _valid_peak(value: object) -> bool:
    return type(value) is int and 0 < value <= _MAX_BYTES


def _bounded_read(path: Path, maximum: int = 32768) -> bytes:
    with path.open("rb") as stream:
        raw = stream.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError("Process evidence read exceeded its bound")
    return raw


def _probe(args: list[str]) -> str:
    result = subprocess.run(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=_PROBE_TIMEOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if len(result.stdout) > 8192:
        raise ValueError("Process query exceeded its output bound")
    return result.stdout.decode("utf-8").strip()


def _windows_processes(port: int, with_runner: bool) -> tuple[str, dict[str, Any]]:
    executable = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    flag = "$true" if with_runner else "$false"
    script = (
        "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
        + _WINDOWS_PROBE
        + f"\nRead-OllamaProcess {port} {flag}"
    )
    result = json.loads(
        _probe([str(executable), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script])
    )
    if not isinstance(result, dict):
        raise ValueError("Invalid Windows process observation")
    return socket.gethostname(), result


def _linux_birth(pid: int) -> tuple[int, str]:
    stat = _bounded_read(Path("/proc") / str(pid) / "stat").decode("utf-8")
    fields = stat.rsplit(") ", 1)[1].split()
    return int(fields[1]), fields[19]


def _linux_listener(output: str, port: int) -> int:
    matching = [
        row
        for line in output.splitlines()
        if len(row := line.split(maxsplit=5)) == 6 and row[3] == f"127.0.0.1:{port}"
    ]
    if len(matching) != 1:
        raise ValueError("Expected one local Ollama listener")
    owners = re.findall(r'"[^"]+",pid=([0-9]+),fd=', matching[0][5])
    if len(set(owners)) != 1:
        raise ValueError("Expected one native listener owner")
    return int(owners[0])


def _linux_runner(server_pid: int) -> tuple[int, str, str, int]:
    children = _probe(["ps", "--ppid", str(server_pid), "-o", "pid="]).split()
    workers = []
    for child in children:
        process = Path("/proc") / str(int(child))
        try:
            image = (process / "exe").readlink().name
            if image not in {"ollama", "llama-server"}:
                continue
            args = _bounded_read(process / "cmdline").decode("utf-8").rstrip("\0").split("\0")
            if image == "ollama" and args[1:2] != ["runner"]:
                continue
            workers.append((process, args))
        except FileNotFoundError:
            continue
    if len(workers) != 1:
        raise ValueError("Expected one live model runner")
    process, args = workers[0]
    runner_pid = int(process.name)
    parent, birth = _linux_birth(runner_pid)
    matches = [args[i + 1] for i, item in enumerate(args[:-1]) if item in {"--model", "-m"}]
    status = _bounded_read(process / "status").decode("utf-8")
    peaks = re.findall(r"^VmHWM:\s+([0-9]+)\s+kB$", status, flags=re.MULTILINE)
    if parent != server_pid or len(matches) != 1 or len(peaks) != 1:
        raise ValueError("Model runner evidence is incomplete")
    if _linux_birth(runner_pid) != (parent, birth):
        raise ValueError("Model runner changed during memory observation")
    return runner_pid, birth, matches[0], int(peaks[0]) * 1024


def _linux_processes(port: int, with_runner: bool) -> tuple[str, dict[str, Any]]:
    server_pid = _linux_listener(_probe(["ss", "-H", "-ltnp4", f"sport = :{port}"]), port)
    if (Path("/proc") / str(server_pid) / "exe").readlink().name != "ollama":
        raise ValueError("Local HTTP listener is not Ollama")
    _, server_birth = _linux_birth(server_pid)
    boot = _bounded_read(Path("/proc/sys/kernel/random/boot_id"), 64).decode("ascii").strip()
    result: dict[str, Any] = {"server_pid": server_pid, "server_birth": server_birth}
    if with_runner:
        pid, birth, path, peak = _linux_runner(server_pid)
        result.update(runner_pid=pid, runner_birth=birth, model_path=path, peak_rss_bytes=peak)
    if _linux_birth(server_pid)[1] != server_birth:
        raise ValueError("Ollama listener changed during memory observation")
    return boot, result


def snapshot_ollama_process(base: str, *, with_runner: bool = False) -> ProcessSnapshot | None:
    """Read the exact local listener and, optionally, its sole model child."""
    try:
        parsed = urlsplit(base)
        if parsed.hostname != "127.0.0.1" or parsed.port is None:
            return None
        if sys.platform == "win32":
            method = _WINDOWS
            host, raw = _windows_processes(parsed.port, with_runner)
        elif sys.platform.startswith("linux"):
            method = _LINUX
            host, raw = _linux_processes(parsed.port, with_runner)
        else:
            return None

        def identity(prefix: str) -> str:
            pid, birth = raw[prefix + "_pid"], raw[prefix + "_birth"]
            if (
                type(pid) is not int
                or not 0 < pid < 2**32
                or re.fullmatch(r"[0-9]{1,24}", birth) is None
            ):
                raise ValueError("Missing process birth identity")
            return content_hash([method, host, pid, birth])

        listener = identity("server")
        if not with_runner:
            return ProcessSnapshot(method, listener)
        peak, path = raw["peak_rss_bytes"], raw["model_path"]
        if not _valid_peak(peak) or not isinstance(path, str) or not path:
            return None
        return ProcessSnapshot(method, listener, identity("runner"), path, peak)
    except (
        OSError,
        subprocess.SubprocessError,
        TypeError,
        ValueError,
        KeyError,
        IndexError,
        RecursionError,
    ):
        return None


def finish_ollama_process_memory(
    base: str, manifest_digest: str, before: ProcessSnapshot
) -> OllamaProcessMemory | None:
    """Bind the selected manifest's weight layer to a stable listener and direct runner."""
    if _SHA256.fullmatch(manifest_digest) is None:
        return None
    after = snapshot_ollama_process(base, with_runner=True)
    if (
        after is None
        or (after.method, after.listener_sha256) != (before.method, before.listener_sha256)
        or after.runner_sha256 is None
        or after.runner_sha256 == after.listener_sha256
        or after.model_path is None
        or after.peak_rss_bytes is None
    ):
        return None
    path = Path(after.model_path)
    blob = _BLOB.fullmatch(path.name)
    if (
        blob is None
        or not path.is_absolute()
        or path.parent.name != "blobs"
        or path.drive.startswith("\\")
    ):
        return None
    try:
        manifest = path.with_name("sha256-" + manifest_digest)
        data = _bounded_read(manifest, 65536)
        if hashlib.sha256(data).hexdigest() != manifest_digest:
            return None
        parsed = json.loads(data)
        if not isinstance(parsed, dict) or not isinstance(parsed.get("layers"), list):
            return None
        sha = blob[1]
        weights = [
            layer
            for layer in parsed["layers"]
            if isinstance(layer, dict)
            and layer.get("mediaType") == "application/vnd.ollama.image.model"
        ]
        if (
            len(weights) != 1
            or weights[0].get("digest") != "sha256:" + sha
            or not path.is_file()
            or weights[0].get("size") != path.stat().st_size
        ):
            return None
    except (OSError, TypeError, ValueError, RecursionError):
        return None
    return OllamaProcessMemory(
        after.method, after.listener_sha256, after.runner_sha256, sha, after.peak_rss_bytes
    )
