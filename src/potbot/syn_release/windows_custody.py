"""Windows DPAPI custody bridge for the signed Syn 0.11.3 operator.

The official Syn runtime remains installed through the signed release machinery.
Until Syn publishes a Potbot-specific host-custody artifact, Potbot stages only
the host-custody helper files from the exact signed release source commit and
verifies their Git blob identities before using Syn's own locked host project.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID, uuid4

from potbot.dependencies import project_root
from potbot.domain.errors import CapabilityUnavailableError, StateMismatchError

if TYPE_CHECKING:
    from .host import WslOperatorHost

SYN_HOST_CUSTODY_VERSION = "0.11.3"
SYN_HOST_CUSTODY_SOURCE_COMMIT = "c48c1ba150dbf3d7b72e06c6413578fb0d1e150c"
SYN_HOST_CUSTODY_MANIFEST_SHA256 = (
    "4547e234b8362ab8e258cc32a49c3ea7aa5a11c03a1bf6115799a81f3ace10ae"
)
SYN_RELEASE_PUBLIC_KEY = "945786a5587110a061a6b73a02057b327f1ce819db4b0b5850201fbca41149cb"
SYN_RELEASE_KEY_SHA256 = "a47f15e010613c0a839a48f2035b8f71d6f9e46ee3df07ed58487079d56ae216"
UV_VERSION = "0.12.23"

PARENT_KEYSTORE_CLIENT = "/usr/local/libexec/potbot-parent-keystore-client"
PARENT_KEYSTORE_ENVIRONMENT = (
    "POTBOT_PARENT_KEYSTORE_HOST",
    "POTBOT_PARENT_KEYSTORE_PORT",
    "POTBOT_PARENT_KEYSTORE_SESSION",
    "POTBOT_PARENT_KEYSTORE_TOKEN",
)
CUSTODY_ENVIRONMENT = (
    "SYN_HOST_CUSTODY_PIPE",
    "SYN_HOST_CUSTODY_CLIENT_WIN",
    "SYN_HOST_CUSTODY_POWERSHELL",
    *PARENT_KEYSTORE_ENVIRONMENT,
)
REQUIRED_MARKER = "POTBOT_WINDOWS_HOST_CUSTODY_REQUIRED"

_WSL_CUSTODY_STARTUP_SECONDS = 300

_QUIESCE_WINDOWS_LIFETIME = r"""& {
$ErrorActionPreference = 'Stop'
$InstallationId = 'POTBOT_INSTALLATION_ID'
$taskName = 'Potbot-SynOperator'
$task = Get-ScheduledTask -TaskName $taskName -TaskPath '\' -ErrorAction SilentlyContinue
if (-not $task) {
    @{profile='potbot.parent-keystore-quiesce/1';state='absent'} | ConvertTo-Json -Compress
    exit 0
}
$currentSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$principalId = $task.Principal.UserId
if ($principalId -notmatch '^S-1-') {
    $principalId = ([Security.Principal.NTAccount]$principalId).Translate(
        [Security.Principal.SecurityIdentifier]).Value
}
$currentDescription = 'Potbot managed Syn operator with Windows DPAPI custody; host ' +
    $InstallationId + '; no automatic restart after faults.'
$legacyDescription = 'Potbot managed Syn operator; host ' +
    $InstallationId + '; no automatic restart after faults.'
if (
    $principalId -cne $currentSid -or
    @($task.Actions).Count -ne 1 -or
    $task.Principal.LogonType -ne 'Interactive' -or
    $task.Principal.RunLevel -ne 'Limited' -or
    $task.Settings.RestartCount -ne 0 -or
    ($task.Description -cne $currentDescription -and
     $task.Description -cne $legacyDescription)
) {
    throw 'Existing Potbot-SynOperator task differs from the managed installation'
}
if ($task.State -eq 'Running') {
    Stop-ScheduledTask -TaskName $taskName -TaskPath '\'
    for ($i = 0; $i -lt 100; $i++) {
        Start-Sleep -Milliseconds 50
        $task = Get-ScheduledTask -TaskName $taskName -TaskPath '\'
        if ($task.State -ne 'Running') { break }
    }
    if ($task.State -eq 'Running') {
        throw 'Managed legacy Syn operator task did not stop'
    }
}
@{profile='potbot.parent-keystore-quiesce/1';state='quiesced'} |
    ConvertTo-Json -Compress
}"""


def _quiesce_windows_lifetime(manager: WslOperatorHost) -> None:
    """Stop only Potbot's exact legacy task before the live parent owns the vault."""
    from .host import run_host, windows_environment

    record = manager._read_receipt()
    identity = record.get("installation_id", "")
    if not isinstance(identity, str) or re.fullmatch(r"[0-9a-f]{32}", identity) is None:
        raise StateMismatchError("Managed WSL host lacks its retained identity")
    script = _QUIESCE_WINDOWS_LIFETIME.replace("POTBOT_INSTALLATION_ID", identity)
    powershell = str(Path(manager.wsl).parent / "WindowsPowerShell/v1.0/powershell.exe")
    raw = run_host(
        [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", script],
        timeout=20,
    )
    try:
        result = json.loads(raw)
    except (TypeError, ValueError):
        raise StateMismatchError(
            "Managed Windows lifetime task returned an invalid receipt"
        ) from None
    if result.get("profile") != "potbot.parent-keystore-quiesce/1" or result.get("state") not in {
        "absent",
        "quiesced",
    }:
        raise StateMismatchError("Managed Windows lifetime task did not quiesce")

    # The old Windows runner may have exited while its WSL user unit survived.
    # Retire that exact managed unit before the live parent authority owns the vault.
    environment = windows_environment()
    unit = "potbot-syn-operator.service"
    command = manager.command("/usr/bin/systemctl", ["--user", "is-active", "--quiet", unit])
    deadline = time.monotonic() + _WSL_CUSTODY_STARTUP_SECONDS
    state = 1
    # A cold guest can accept commands before systemd has started the user bus.
    delay = 1
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            state = subprocess.run(
                command,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=min(remaining, 120),
                check=False,
            ).returncode
        except subprocess.TimeoutExpired:
            # Only the read-only status probe can be retried safely.
            state = 1
        if state != 1:
            break
        time.sleep(min(delay, max(0, deadline - time.monotonic())))
        delay = min(5, delay * 2)
    if state == 0:
        stopped = subprocess.run(
            manager.command("/usr/bin/systemctl", ["--user", "stop", unit]),
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
            check=False,
        )
        if stopped.returncode:
            raise CapabilityUnavailableError("Retired managed WSL operator service did not stop")
    elif state not in {3, 4}:
        raise CapabilityUnavailableError(
            "Retired managed WSL operator service state is unavailable"
        )


# Git blob identities from Syn v0.11.3 / source commit above. The signed release
# manifest independently pins that source commit. Runtime download is therefore
# bounded to this exact reviewed tree rather than a branch or "latest" URL.
_SOURCE_FILES: dict[str, tuple[str, int]] = {
    "pyproject.toml": ("42308fba45d4a2244502c673aef8e44f80878f5d", 65536),
    "uv.lock": ("c1b62d210da32188859a0444419566e45424f821", 2097152),
    "pipe-client.ps1": ("146c4f22fe9c5bb624b3aa12e74dd8bc5c78046b", 131072),
    "syn_host_custody/__init__.py": ("40d9b1144cffe344f4338133d0131274b54094c3", 65536),
    "syn_host_custody/broker.py": ("3eb38ac4ccc14650cab4ac217c1a15b4ed88deec", 262144),
    "syn_host_custody/core.py": ("c1e5cc417dd0ffc758dd36d8eb4b96d7ddb56460", 262144),
    "syn_host_custody/merkle.py": ("e4d385993a1687517beba902d68f87f16640800e", 131072),
    "syn_host_custody/owner.py": ("6de5049d993b581435384d0d4428bd5fb770777f", 131072),
    "syn_host_custody/peer_record.py": ("e3ca5fc8881846fc35451e74d2a7677b32a2d971", 131072),
    "syn_host_custody/selected_key.py": ("e56e51d130344fbb98de56ed94972697d5dfe212", 262144),
    "syn_host_custody/enrollment_session.py": ("50376fe75a4a3005468f71b6ec9d0c04b08452dd", 262144),
}
_RAW_ROOT = (
    "https://raw.githubusercontent.com/Synsphere/syn/"
    + SYN_HOST_CUSTODY_SOURCE_COMMIT
    + "/host-custody/"
)

RUNNER_SOURCE = r"""# Potbot-owned lifetime wrapper for Syn's Windows DPAPI custody broker.
from __future__ import annotations
import argparse
import ctypes
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from ctypes import wintypes

ENV_NAMES = (
    "SYN_HOST_CUSTODY_PIPE",
    "SYN_HOST_CUSTODY_CLIENT_WIN",
    "SYN_HOST_CUSTODY_POWERSHELL",
    "POTBOT_WINDOWS_HOST_CUSTODY_REQUIRED",
)


def creation_filetime() -> int:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    kernel.GetProcessTimes.restype = wintypes.BOOL
    values = [wintypes.FILETIME() for _ in range(4)]
    handle = kernel.GetCurrentProcess()
    if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in values)):
        raise ctypes.WinError(ctypes.get_last_error())
    return (values[0].dwHighDateTime << 32) | values[0].dwLowDateTime


def health(powershell: str, client: str, pipe: str) -> bool:
    try:
        result = subprocess.run(
            [
                powershell,
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                client,
                "-Pipe",
                pipe,
            ],
            input='{"op":"health"}\n',
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if result.returncode or len(result.stdout) > 4096:
            return False
        body = json.loads(result.stdout)
        return (
            body.get("ok") is True
            and body.get("result", {}).get("profile") == "syn.host-custody/1"
            and body.get("result", {}).get("ready") is True
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--wsl", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--client", required=True)
    args = parser.parse_args()
    project = Path(args.project).resolve(strict=True)
    client = Path(args.client).resolve(strict=True)
    powershell = str(Path(args.wsl).parent / "WindowsPowerShell/v1.0/powershell.exe")
    pipe = "SynHostCustody-" + secrets.token_hex(16)
    broker = subprocess.Popen(
        [
            sys.executable,
            "-B",
            "-m",
            "syn_host_custody.broker",
            "--pipe",
            pipe,
            "--owner-pid",
            str(os.getpid()),
            "--owner-created",
            str(creation_filetime()),
        ],
        cwd=project,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        for _ in range(100):
            if broker.poll() is not None:
                return 3
            if health(powershell, str(client), pipe):
                break
            time.sleep(0.1)
        else:
            return 4

        environment = dict(os.environ)
        environment.update(
            {
                "SYN_HOST_CUSTODY_PIPE": pipe,
                "SYN_HOST_CUSTODY_CLIENT_WIN": str(client),
                "SYN_HOST_CUSTODY_POWERSHELL": powershell,
                "POTBOT_WINDOWS_HOST_CUSTODY_REQUIRED": "1",
                "WSLENV": (
                    "SYN_HOST_CUSTODY_PIPE/u:"
                    "SYN_HOST_CUSTODY_CLIENT_WIN/u:"
                    "SYN_HOST_CUSTODY_POWERSHELL/pu:"
                    "POTBOT_WINDOWS_HOST_CUSTODY_REQUIRED/u"
                ),
            }
        )
        prefix = [
            args.wsl,
            "--distribution",
            "Potbot-SynOperator",
            "--user",
            "synoperator",
            "--exec",
            "/usr/bin/systemctl",
            "--user",
        ]
        imported = subprocess.run(
            [*prefix, "import-environment", *ENV_NAMES],
            env=environment,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if imported.returncode:
            return imported.returncode
        service = subprocess.run(
            [*prefix, "--wait", "restart", "potbot-syn-operator.service"],
            env=environment,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return service.returncode
    finally:
        if broker.poll() is None:
            broker.terminate()
            try:
                broker.wait(timeout=8)
            except subprocess.TimeoutExpired:
                broker.kill()
                broker.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
"""


def require_windows_custody_policy(selected: dict[str, object]) -> None:
    expected = {
        "repository": "Synsphere/syn",
        "version": SYN_HOST_CUSTODY_VERSION,
        "minimum_version": SYN_HOST_CUSTODY_VERSION,
        "source_commit": SYN_HOST_CUSTODY_SOURCE_COMMIT,
        "manifest_sha256": SYN_HOST_CUSTODY_MANIFEST_SHA256,
        "public_key": SYN_RELEASE_PUBLIC_KEY,
        "release_key_sha256": SYN_RELEASE_KEY_SHA256,
        "mode": "operator",
    }
    # Existing authorities remain usable with their exact original policy.
    legacy = {
        **expected,
        "version": "0.11.0",
        "minimum_version": "0.11.0",
        "source_commit": "3ed8a43c7e08480b4e5ce13c9e4720c3001b70dc",
        "manifest_sha256": "bb496a73ebd9d37018f6274a6dc29e4e20f03b96b9ab4e687289dcf6a2ac9a6e",
    }
    previous_context = {
        **expected,
        "version": "0.11.2",
        "minimum_version": "0.11.2",
        "source_commit": "44c1bc634ba08a1ab2e75ed8b18e1d4054369874",
        "manifest_sha256": "2a53de5ff8efac87eef92e87e39371b5be7990c7a2b0969cae066293e0edcab1",
    }
    previous = {
        **expected,
        "version": "0.11.1",
        "minimum_version": "0.11.1",
        "source_commit": "06f1227ecefd78792b5524dd5b46ab5e8b78284c",
        "manifest_sha256": "8eaab4896e8a7d0561c8223d8e597f170d863e582387cd735ee2243daddac3bc",
    }
    if not any(
        all(selected.get(name) == value for name, value in candidate.items())
        for candidate in (expected, previous_context, previous, legacy)
    ):
        raise StateMismatchError(
            "Windows DPAPI custody requires an exact signed Syn 0.11.3, 0.11.2, 0.11.1, or 0.11.0 policy"
        )


def _git_blob_sha1(data: bytes) -> str:
    payload = f"blob {len(data)}\0".encode("ascii") + data
    return hashlib.sha1(payload, usedforsecurity=False).hexdigest()


def _verify_source(path: Path, relative: str) -> None:
    expected, limit = _SOURCE_FILES[relative]
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise StateMismatchError("Syn host-custody source staging is incomplete or redirected")
    if _git_blob_sha1(path.read_bytes()) != expected:
        raise StateMismatchError("Syn host-custody source differs from the signed release commit")


def _download_source(relative: str) -> bytes:
    expected, limit = _SOURCE_FILES[relative]
    url = _RAW_ROOT + relative
    request = urllib.request.Request(
        url,
        headers={
            "Accept-Encoding": "identity",
            "User-Agent": "potbot-syn-host-custody/1",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            if (
                response.status != 200
                or response.headers.get("Content-Encoding", "identity") != "identity"
                or response.geturl() != url
            ):
                raise CapabilityUnavailableError(
                    "Syn host-custody source download was redirected or encoded unexpectedly"
                )
            data = response.read(limit + 1)
    except OSError as error:
        raise CapabilityUnavailableError(
            "Syn 0.11.3 Windows host-custody source could not be downloaded"
        ) from error
    if not 0 < len(data) <= limit or _git_blob_sha1(data) != expected:
        raise StateMismatchError("Downloaded Syn host-custody source differs from its pinned blob")
    return bytes(data)


def _stage_source(host_root: Path) -> Path:
    parent = host_root / "host-custody"
    parent.mkdir(parents=True, exist_ok=True)
    if parent.is_symlink():
        raise StateMismatchError("Windows host-custody cache is redirected")
    target = parent / SYN_HOST_CUSTODY_SOURCE_COMMIT
    if target.exists() or target.is_symlink():
        if target.is_symlink() or not target.is_dir():
            raise StateMismatchError("Windows host-custody source cache is invalid")
        for relative in _SOURCE_FILES:
            _verify_source(target / relative, relative)
        return target

    pending = parent / (".pending-" + uuid4().hex)
    pending.mkdir()
    try:
        for relative in _SOURCE_FILES:
            path = pending / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as output:
                output.write(_download_source(relative))
        for relative in _SOURCE_FILES:
            _verify_source(pending / relative, relative)
        os.rename(pending, target)
    finally:
        shutil.rmtree(pending, ignore_errors=True)
    return target


def _uv_executable() -> Path:
    candidates: list[Path] = []
    supplied = os.environ.get("POTBOT_UV_EXECUTABLE")
    if supplied:
        candidates.append(Path(supplied))
    candidates.append(project_root() / ".potbot/runtime/uv/uv.exe")
    found = shutil.which("uv")
    if found:
        candidates.append(Path(found))
    for candidate in candidates:
        try:
            selected = candidate.resolve(strict=True)
            result = subprocess.run(
                [str(selected), "--version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0 and result.stdout.strip().startswith("uv " + UV_VERSION):
            return selected
    raise CapabilityUnavailableError(
        "Windows DPAPI custody requires Potbot's pinned uv 0.12.23 launcher"
    )


@contextmanager
def _custody_setup_lock(host_root: Path) -> Iterator[None]:
    host_root.mkdir(parents=True, exist_ok=True)
    path = host_root / ".host-custody.lock"
    if path.is_symlink():
        raise StateMismatchError("Windows host-custody setup lock is redirected")
    with path.open("a+b") as lock:
        lock.seek(0, os.SEEK_END)
        if lock.tell() == 0:
            lock.write(b"\0")
            lock.flush()
            os.fsync(lock.fileno())
        lock.seek(0)
        try:
            import msvcrt

            cast(Any, msvcrt).locking(lock.fileno(), cast(Any, msvcrt).LK_NBLCK, 1)
        except OSError:
            raise StateMismatchError("Another Windows host-custody setup is in progress") from None
        try:
            yield
        finally:
            lock.seek(0)
            cast(Any, msvcrt).locking(lock.fileno(), cast(Any, msvcrt).LK_UNLCK, 1)


def prepare_windows_host_custody(host_root: Path) -> dict[str, Path | str]:
    if os.name != "nt":
        raise CapabilityUnavailableError("Windows host custody preparation requires Windows")
    with _custody_setup_lock(host_root):
        source = _stage_source(host_root)
        uv = _uv_executable()
        environment = dict(os.environ)
        environment["UV_PROJECT_ENVIRONMENT"] = str(source / ".venv")
        result = subprocess.run(
            [
                str(uv),
                "sync",
                "--project",
                str(source),
                "--locked",
                "--no-dev",
                "--python",
                "3.12",
                "--managed-python",
            ],
            env=environment,
            capture_output=True,
            timeout=600,
            check=False,
        )
        if result.returncode:
            raise CapabilityUnavailableError(
                "Syn 0.11.3 Windows host-custody locked environment could not be prepared"
            )
        python = source / ".venv/Scripts/python.exe"
        client = source / "pipe-client.ps1"
        if not python.is_file():
            raise CapabilityUnavailableError("Syn Windows host-custody Python is unavailable")
        _verify_source(client, "pipe-client.ps1")
        runner = source / "potbot-host-custody-runner.py"
        raw = RUNNER_SOURCE.encode("utf-8")
        if runner.exists() or runner.is_symlink():
            if runner.is_symlink() or runner.read_bytes() != raw:
                raise StateMismatchError("Existing Potbot host-custody lifetime runner differs")
        else:
            with runner.open("xb") as output:
                output.write(raw)
        server_raw = Path(__file__).with_name("parent_keystore_server.py").read_bytes()
        server_digest = hashlib.sha256(server_raw).hexdigest()
        server = source / f"potbot-parent-keystore-server-{server_digest[:16]}.py"
        if server.exists() or server.is_symlink():
            if server.is_symlink() or server.read_bytes() != server_raw:
                raise StateMismatchError("Existing Potbot parent-keystore server differs")
        else:
            with server.open("xb") as output:
                output.write(server_raw)
    return {
        "profile": "potbot.syn-windows-host-custody/1",
        "version": SYN_HOST_CUSTODY_VERSION,
        "source_commit": SYN_HOST_CUSTODY_SOURCE_COMMIT,
        "project": source,
        "python": python,
        "client": client,
        "runner": runner,
        "parent_server": server,
    }


def _process_creation_filetime() -> int:
    if os.name != "nt":
        raise CapabilityUnavailableError("Windows process identity requires Windows")
    import ctypes
    from ctypes import wintypes

    kernel = cast(Any, ctypes).WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    ]
    kernel.GetProcessTimes.restype = wintypes.BOOL
    values = [wintypes.FILETIME() for _ in range(4)]
    handle = kernel.GetCurrentProcess()
    if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in values)):
        raise cast(Any, ctypes).WinError(cast(Any, ctypes).get_last_error())
    return (values[0].dwHighDateTime << 32) | values[0].dwLowDateTime


_WSL_NETWORK_IDENTITY = r"""
import ipaddress, json, socket, struct
routes = []
with open('/proc/net/route', encoding='ascii') as stream:
    for line in stream:
        fields = line.split()
        if len(fields) >= 4 and fields[1] == '00000000' and int(fields[3], 16) & 2:
            routes.append(fields[2])
if len(routes) != 1:
    raise SystemExit(2)
host = socket.inet_ntoa(struct.pack('<L', int(routes[0], 16)))
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
    probe.connect((host, 9))
    guest = probe.getsockname()[0]
for value in (host, guest):
    address = ipaddress.ip_address(value)
    if address.version != 4 or not address.is_private or address.is_loopback:
        raise SystemExit(3)
if host == guest:
    raise SystemExit(4)
print(json.dumps({'host': host, 'guest': guest}, sort_keys=True))
"""

_RECEIVE_PARENT_CLIENT = r"""
import hashlib, os, pathlib, stat, sys
path = pathlib.Path(sys.argv[1])
expected = sys.argv[2]
payload = sys.stdin.buffer.read(512 * 1024 + 1)
if len(payload) > 512 * 1024 or hashlib.sha256(payload).hexdigest() != expected:
    raise SystemExit(64)
path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
parent = path.parent.lstat()
if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0 or parent.st_mode & 0o022:
    raise SystemExit(65)
managed = b'#!/usr/bin/python3.12\n# Managed by Potbot parent keystore client v1\n'
if path.exists() or path.is_symlink():
    info = path.lstat()
    current = path.read_bytes() if stat.S_ISREG(info.st_mode) else b''
    if (path.is_symlink() or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o755
            or (current != payload and not current.startswith(managed))):
        raise SystemExit(66)
    if current == payload:
        raise SystemExit(0)
temporary = path.with_name('.' + path.name + '.pending')
try:
    temporary.unlink(missing_ok=True)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o755)
    with os.fdopen(fd, 'wb') as output:
        output.write(payload)
        output.flush()
        os.fsync(output.fileno())
    os.chown(temporary, 0, 0)
    os.chmod(temporary, 0o755)
    os.replace(temporary, path)
finally:
    temporary.unlink(missing_ok=True)
"""


def _wsl_network_identity(manager: WslOperatorHost) -> tuple[str, str]:
    from .host import run_host

    raw = run_host(
        manager.command("/usr/bin/python3.12", ["-I", "-B", "-c", _WSL_NETWORK_IDENTITY]),
        timeout=_WSL_CUSTODY_STARTUP_SECONDS,
    )
    try:
        value = json.loads(raw)
        host, guest = value["host"], value["guest"]
        for candidate in (host, guest):
            address = ipaddress.ip_address(candidate)
            if address.version != 4 or not address.is_private or address.is_loopback:
                raise ValueError
    except (KeyError, TypeError, ValueError):
        raise CapabilityUnavailableError(
            "Managed WSL private network identity is invalid"
        ) from None
    if host == guest:
        raise CapabilityUnavailableError("Managed WSL private network identity is invalid")
    return host, guest


def _parent_client_payload() -> bytes:
    source = Path(__file__).with_name("parent_keystore_client.py").read_bytes()
    return b"#!/usr/bin/python3.12\n# Managed by Potbot parent keystore client v1\n" + source


def _install_parent_client(manager: WslOperatorHost) -> str:
    from .host import DISTRO, windows_environment

    payload = _parent_client_payload()
    expected = hashlib.sha256(payload).hexdigest()
    result = subprocess.run(
        [
            manager.wsl,
            "--distribution",
            DISTRO,
            "--user",
            "root",
            "--cd",
            "/",
            "--exec",
            "/usr/bin/python3.12",
            "-I",
            "-B",
            "-c",
            _RECEIVE_PARENT_CLIENT,
            PARENT_KEYSTORE_CLIENT,
            expected,
        ],
        input=payload,
        capture_output=True,
        timeout=_WSL_CUSTODY_STARTUP_SECONDS,
        check=False,
        env=windows_environment(),
    )
    if result.returncode or len(result.stdout) + len(result.stderr) > 65536:
        raise CapabilityUnavailableError(
            "Managed WSL parent-keystore client could not be installed"
        )
    return PARENT_KEYSTORE_CLIENT


def _allocate_parent_port(host: str) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, cast(Any, socket).SO_EXCLUSIVEADDRUSE, 1)
        probe.bind((host, 0))
        return int(probe.getsockname()[1])


def _parent_environment(
    *, host: str, port: int, session: str, token: str, client: str
) -> dict[str, str]:
    values = {
        "SYN_HOST_CUSTODY_PIPE": session,
        # Syn 0.11 still names these as Windows/PowerShell paths. For Potbot's
        # hardened WSL host they deliberately point at the same native Linux
        # compatibility executable; no Windows path or executable enters WSL.
        "SYN_HOST_CUSTODY_CLIENT_WIN": client,
        "SYN_HOST_CUSTODY_POWERSHELL": client,
        "POTBOT_PARENT_KEYSTORE_HOST": host,
        "POTBOT_PARENT_KEYSTORE_PORT": str(port),
        "POTBOT_PARENT_KEYSTORE_SESSION": session,
        "POTBOT_PARENT_KEYSTORE_TOKEN": token,
        REQUIRED_MARKER: "1",
    }
    values["WSLENV"] = ":".join(name + "/u" for name in (*CUSTODY_ENVIRONMENT, REQUIRED_MARKER))
    return values


def _health_via_wsl(
    manager: WslOperatorHost,
    environment: dict[str, str],
    client: str,
    *,
    timeout: float = 5,
) -> bool:
    try:
        result = subprocess.run(
            manager.command(client, ["-Pipe", environment["SYN_HOST_CUSTODY_PIPE"]]),
            input='{"op":"health"}\n',
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=environment,
        )
        if result.returncode or len(result.stdout) > 4096:
            return False
        body = json.loads(result.stdout)
        return (
            body.get("ok") is True
            and body.get("result", {}).get("profile") == "syn.host-custody/1"
            and body.get("result", {}).get("ready") is True
        )
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def _custody_stage(stage: str) -> None:
    print("POTBOT_CORE_STAGE=" + stage, flush=True)


def _tcp_via_wsl(manager: WslOperatorHost, host: str, port: int, *, timeout: float = 4) -> bool:
    from .host import windows_environment

    # A bare TCP probe carries no credentials and never grants access.
    code = (
        "import socket,sys;s=socket.create_connection((sys.argv[1],int(sys.argv[2])),2);s.close()"
    )
    try:
        result = subprocess.run(
            manager.command("/usr/bin/python3.12", ["-I", "-c", code, host, str(port)]),
            capture_output=True,
            timeout=timeout,
            check=False,
            env=windows_environment(),
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@contextmanager
def windows_host_custody(
    manager: WslOperatorHost, *, deployment_id: UUID | None = None
) -> Iterator[dict[str, str]]:
    if os.name != "nt":
        raise CapabilityUnavailableError("Windows host custody requires Windows")
    if deployment_id is not None and (type(deployment_id) is not UUID or deployment_id.int == 0):
        raise StateMismatchError("Independent custody requires a nonzero deployment UUID")
    vault_arguments: list[str] = []
    log_root = manager.root
    if deployment_id is None:
        _custody_stage("custody-quiesce")
        _quiesce_windows_lifetime(manager)
    else:
        # Separate deployments retain their own DPAPI vault and exclusive lock.
        # Never stop the existing operator merely to create another authority.
        log_root = manager.root / "deployments" / deployment_id.hex
        if log_root.resolve() != log_root or any(
            part.is_symlink() or part.is_junction() for part in (log_root, *log_root.parents)
        ):
            raise StateMismatchError("Independent custody storage is redirected")
        log_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        vault_arguments = ["--vault-directory", str(log_root / "vault")]
    _custody_stage("custody-prepare")
    runtime = prepare_windows_host_custody(manager.root)
    project = Path(runtime["project"])
    python = Path(runtime["python"])
    server = Path(runtime["parent_server"])
    _custody_stage("custody-network")
    host, guest = _wsl_network_identity(manager)
    client = _install_parent_client(manager)
    port = _allocate_parent_port(host)
    session = "SynHostCustody-" + secrets.token_hex(16)
    token = secrets.token_hex(32)
    from .host import windows_environment

    environment = windows_environment()
    environment.update(
        _parent_environment(host=host, port=port, session=session, token=token, client=client)
    )
    log_path = log_root / "parent-keystore-authority.log"
    _custody_stage("custody-authority")
    print(f"[Potbot custody] authority log: {log_path}", flush=True)
    print(f"[Potbot custody] endpoint {host}:{port}; expected WSL peer {guest}", flush=True)
    with log_path.open("wb") as log:
        parent = subprocess.Popen(
            [
                str(python),
                "-I",
                "-B",
                str(server),
                "--host",
                host,
                "--guest",
                guest,
                "--port",
                str(port),
                "--session",
                session,
                "--owner-pid",
                str(os.getpid()),
                "--owner-created",
                str(_process_creation_filetime()),
                *vault_arguments,
            ],
            cwd=project,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={
                **windows_environment(),
                "PYTHONNOUSERSITE": "1",
                "POTBOT_PARENT_KEYSTORE_SERVER_TOKEN": token,
            },
        )
        try:
            # The vault may briefly wait for a retired authority to release it.
            # Inspect the actual listener only once it is ready; a firewall
            # change cannot fix a server that never bound its socket.
            ready_deadline = time.monotonic() + 20
            while parent.poll() is None and time.monotonic() < ready_deadline:
                if b"[Potbot custody] authority listening" in log_path.read_bytes()[-4096:]:
                    from .custody_firewall import ensure_custody_firewall

                    ensure_custody_firewall(
                        manager,
                        python=python,
                        host=host,
                        guest=guest,
                        port=port,
                        authority_pid=parent.pid,
                        controller_created=_process_creation_filetime(),
                        tcp_probe=lambda: _tcp_via_wsl(manager, host, port),
                        stage=_custody_stage,
                    )
                    break
                time.sleep(0.2)
            else:
                if parent.poll() is None:
                    _custody_stage("custody-tcp-failed")
                    raise CapabilityUnavailableError(
                        "Syn parent keystore authority did not report a listening socket; "
                        f"firewall repair was not attempted. Inspect {log_path}"
                    )
            _custody_stage("custody-tcp")
            deadline = time.monotonic() + 30
            connected = False
            while time.monotonic() < deadline:
                if parent.poll() is not None:
                    log.flush()
                    try:
                        os.fsync(log.fileno())
                    except OSError:
                        pass
                    detail = log_path.read_text(encoding="utf-8", errors="replace")[-4096:].strip()
                    suffix = ""
                    if detail:
                        suffix = ": " + detail.splitlines()[-1][:500]
                    raise CapabilityUnavailableError(
                        "Syn parent keystore authority exited during startup"
                        + suffix
                        + f"; inspect {log_path}"
                    )
                remaining = deadline - time.monotonic()
                if not connected and remaining > 0:
                    connected = _tcp_via_wsl(manager, host, port, timeout=min(4, remaining))
                    if connected:
                        _custody_stage("custody-auth")
                if connected:
                    remaining = deadline - time.monotonic()
                    if remaining > 0 and _health_via_wsl(
                        manager, environment, client, timeout=min(5, remaining)
                    ):
                        break
                time.sleep(0.25)
            else:
                stage = "custody-auth-failed" if connected else "custody-tcp-failed"
                _custody_stage(stage)
                reason = (
                    "authenticated health check failed"
                    if connected
                    else "WSL-to-Windows TCP connection failed"
                )
                raise CapabilityUnavailableError(
                    f"Syn parent keystore {reason}; inspect {log_path}"
                )
            _custody_stage("custody-ready")
            yield environment
        finally:
            if parent.poll() is None:
                parent.terminate()
                try:
                    parent.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    parent.kill()
                    parent.wait(timeout=5)
