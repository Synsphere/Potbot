"""Windows handoff for Potbot's mandatory Linux/WSL core runtime.

The native Windows service continues to own PostgreSQL, API, hosted workers and
the Next.js UI.  This module provisions and supervises the mandatory Linux-only
operator/Xpra/sandbox layer inside Potbot's already-owned WSL distribution.

The restricted application DSN and ephemeral runtime capabilities are inherited
by the one WSL child through WSLENV. Administrative database credentials remain
on Windows, and keystore operations use the authenticated parent TCP authority.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import time
from collections import deque
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Full, Queue
from typing import TYPE_CHECKING, TextIO
from uuid import UUID

from potbot.dependencies import project_root
from potbot.domain.errors import CapabilityUnavailableError, DomainError, StateMismatchError

if TYPE_CHECKING:
    from potbot.service import ServiceConfig
    from potbot.syn_release.host import WslOperatorHost

_SOURCE_TOP = (
    "README.md",
    "pyproject.toml",
    "uv.lock",
    "src",
    "scripts",
    "skills",
    "sandbox/clients",
    "sandbox/qualification",
    "native/potbot-cgroup-join",
    "native/potbot-identity",
    "vocab",
)
_SANDBOX_IMAGE_INPUTS = (
    "src/potbot/tools/xpra_browser_worker.py",
    "src/potbot/tools/browser_https_routes.py",
    "src/potbot/tools/python_profile_worker.py",
    "src/potbot/tools/queue_transport_worker.py",
    "src/potbot/tools/native_model_worker.py",
    "sandbox",
    "scripts/sandbox_image_manifest.py",
    "docs/implementation/28-shared-model-library-and-download-admission.md",
    "scripts/qualify_shared_workspace.py",
    "scripts/check_model_cache_policy.py",
    "scripts/model_store_operator.py",
    "scripts/check_shared_tool_install.py",
    "src/potbot/tools/shared_tool_store.py",
    "tests/unit/test_shared_tool_store.py",
    "tests/unit/test_shared_tool_install_gate.py",
    "docs/implementation/29-shared-tool-installation-and-clean-checkouts.md",
    "src/potbot/tools/shared_model_library.py",
    "src/potbot/tools/model_cache_routes.py",
    "tests/unit/test_shared_model_library.py",
    "tests/unit/test_model_cache_routes.py",
    "src/potbot/tools/workspace_concurrency.py",
    "src/potbot/tools/shared_workspace_isolation.py",
    "src/potbot/context/model.py",
    "src/potbot/context/projection.py",
    "src/potbot/tools/supervisor.py",
    "src/potbot/tools/worker_telemetry.py",
    "src/potbot/tools/gui_audit_verification.py",
    "src/potbot/evaluation/sandbox_worker_acceptance.py",
    "src/potbot/tools/agent_homes.py",
    "src/potbot/tools/agent_skeleton.py",
    "src/potbot/tools/agent_skeleton",
    "src/potbot/tools/shared_bash_sessions.py",
    "tests/unit/test_agent_skeleton.py",
    "src/potbot/tools/github_concurrency.py",
    "tests/unit/test_workspace_concurrency.py",
    "tests/unit/test_shared_workspace_isolation.py",
    "tests/unit/test_workspace_qualification_smoke.py",
    "tests/unit/test_sandbox_image_manifest.py",
    ".github/workflows/sandbox-system-image.yml",
)
_SKIP_NAMES = {
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".git",
    ".venv",
    ".potbot",
    "node_modules",
    ".next",
}
_MAX_SOURCE_BYTES = 160 * 1024 * 1024
_MAX_PROCESS_LOG_BYTES = 128 * 1024
_MAX_WSL_TRANSFER_OUTPUT = 64 * 1024
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_COMMIT = re.compile(r"[0-9a-f]{40}\Z")
_BOOTSTRAP_FAILED_STAGE = re.compile(r"^POTBOT_BOOTSTRAP_FAILED_STAGE=([a-z0-9-]+)$", re.MULTILINE)
_QUALIFICATION_STAGE = re.compile(r"^POTBOT_QUALIFICATION_STAGE=([a-z0-9-]+)$", re.MULTILINE)

UV_VERSION = "0.12.23"
UV_URL = (
    "https://github.com/astral-sh/uv/releases/download/0.12.23/uv-x86_64-unknown-linux-gnu.tar.gz"
)
UV_SHA256 = "9167d72b3319674b6303c4cbe071854bba13ebdf3d76b1a7cbdc175471fb66d6"
COSIGN_VERSION = "3.1.3"
COSIGN_URL = "https://github.com/sigstore/cosign/releases/download/v3.1.3/cosign-linux-amd64"
COSIGN_SHA256 = "4629c757b7618056f8ddd7e2625ae9fdd94c0372a65049520bc7d9df9efc7f71"

WSL_KERNEL_TAG = "v0.5.0.dev13"
WSL_KERNEL_RELEASE = "6.18.54.1-microsoft-standard-WSL2-potbot-ns-taskstats"
WSL_KERNEL_ARCHIVE_SHA256 = "b814f2e50df83aa7fd0c5b7ca7ea8df3fa0b8694bb62ef8b8721033f1788f0c4"
WSL_KERNEL_MANIFEST_SHA256 = "7da3d6b6bbc778df001f557107c66d377c676a1e1d2410043ac843cebf81554e"
WSL_KERNEL_PUBLIC_KEY = "945786a5587110a061a6b73a02057b327f1ce819db4b0b5850201fbca41149cb"

_ROOT_BOOTSTRAP = r"""
set -eu
stage="bootstrap"
progress() {
  stage="$1"
  printf '[Potbot WSL] %s\n' "$stage" >&2
}
progress "bootstrap"
cleanup_path=""
finish() {
  code=$?
  if [ -n "$cleanup_path" ]; then
    rm -rf "$cleanup_path" || true
  fi
  if [ "$code" -ne 0 ]; then
    printf 'POTBOT_BOOTSTRAP_FAILED_STAGE=%s\n' "$stage" >&2
  fi
  exit "$code"
}
trap finish 0

bundle="$1"
source_sha="$2"
uv_url="$3"
uv_sha="$4"
cosign_url="$5"
cosign_sha="$6"
host_free_bytes="$7"
case "$host_free_bytes" in ''|*[!0-9]*) exit 32;; esac
test -f "$bundle"
test "${#source_sha}" -eq 64

progress "ubuntu-release"
. /etc/os-release
test "$ID" = ubuntu
test "$VERSION_ID" = 24.04
export DEBIAN_FRONTEND=noninteractive

progress "ubuntu-repositories"
# An already provisioned guest must boot without working package mirrors.
core_packages="ca-certificates curl python3.12 python3.12-venv python3.12-dev
  xauth bubblewrap uidmap libseccomp2 strace build-essential python3-dbus-next
  skopeo umoci jq util-linux xserver-xorg-video-dummy python3-gi-cairo libx264-164"
core_installed() {
  statuses="$(dpkg-query -W -f='${db:Status-Status}\n' "$@" 2>/dev/null)" || return 1
  test "$(printf '%s\n' "$statuses" | grep -cx installed)" -eq "$#"
}
if ! core_installed $core_packages; then
  apt-get -o Acquire::Retries=3 update
  apt-get install --yes --no-install-recommends software-properties-common
  command -v add-apt-repository >/dev/null
  add-apt-repository --yes universe
  apt-get -o Acquire::Retries=3 update
  progress "core-packages"
  apt-get install --yes --no-install-recommends $core_packages
  core_installed $core_packages
else
  progress "core-packages"
  echo "[Potbot WSL] required Ubuntu packages already installed" >&2
fi

progress "xpra-packages"
xpra_version="6.5.5-r0-1"
xpra_web_version="21-r1-1"
xpra_installed() {
  test "$(dpkg-query -W -f='${db:Status-Status} ${Version}' "$1" 2>/dev/null)" \
    = "installed $2"
}
if ! xpra_installed xpra "$xpra_version" || ! xpra_installed xpra-x11 "$xpra_version" \
  || ! xpra_installed xpra-html5 "$xpra_web_version"; then
  cleanup_path="$(mktemp -d /var/tmp/potbot-xpra.XXXXXX)"
  chmod 0755 "$cleanup_path"
  curl --proto '=https' --tlsv1.2 --fail --location --silent --show-error \
    https://xpra.org/xpra.asc -o "$cleanup_path/xpra.asc"
  printf '%s  %s\n' \
    4df3209ea4b759f0b5838b60baedb6893ec62df7abad9046462176a6e6a7ed7d \
    "$cleanup_path/xpra.asc" | sha256sum --check --status
  chmod 0644 "$cleanup_path/xpra.asc"
  cat > "$cleanup_path/xpra.sources" <<EOF
Types: deb
URIs: https://xpra.org
Suites: noble
Components: main
Signed-By: $cleanup_path/xpra.asc
EOF
  apt-get -o "Dir::Etc::sourcelist=$cleanup_path/xpra.sources" update
  apt-get -o "Dir::Etc::sourcelist=$cleanup_path/xpra.sources" \
    install --yes --no-install-recommends \
    "xpra=$xpra_version" "xpra-x11=$xpra_version" "xpra-common=$xpra_version" \
    "xpra-client=$xpra_version" "xpra-client-gtk3=$xpra_version" \
    "xpra-server=$xpra_version" "xpra-codecs=$xpra_version" \
    "xpra-html5=$xpra_web_version"
  rm -f "$cleanup_path/xpra.asc" "$cleanup_path/xpra.sources"
  rmdir "$cleanup_path"
  cleanup_path=""
fi
xpra_installed xpra "$xpra_version"
xpra_installed xpra-x11 "$xpra_version"
xpra_installed xpra-html5 "$xpra_web_version"
command -v xpra >/dev/null
command -v bwrap >/dev/null
command -v xauth >/dev/null
command -v skopeo >/dev/null
command -v umoci >/dev/null
command -v strace >/dev/null
command -v setpriv >/dev/null

progress "runtime-directories"
install -d -m 0755 -o root -g root /usr/local/libexec
install -d -m 0755 -o root -g root /var/lib/potbot
install -d -m 0755 -o root -g root /var/lib/potbot/core-source
# Serialize source staging/sync against explicitly reviewed venv maintenance.
retention_lock=/var/lib/potbot/core-source/.retention.lock
test ! -L "$retention_lock"
exec 9>"$retention_lock"
flock -n 9 || exit 32

progress "uv"
uv_dir=/usr/local/libexec/potbot-uv-0.12.23
uv_bin="$uv_dir/uv"
uv_marker="$uv_dir/.archive-sha256"
if [ -e "$uv_dir" ]; then
  test -x "$uv_bin"
  test -f "$uv_marker"
  test "$(cat "$uv_marker")" = "$uv_sha"
else
  cleanup_path="$(mktemp -d /var/tmp/potbot-uv.XXXXXX)"
  curl --proto '=https' --tlsv1.2 --fail --location --silent --show-error \
    "$uv_url" -o "$cleanup_path/uv.tar.gz"
  test "$(sha256sum "$cleanup_path/uv.tar.gz" | awk '{print $1}')" = "$uv_sha"
  install -d -m 0755 -o root -g root "$uv_dir"
  tar -xzf "$cleanup_path/uv.tar.gz" -C "$cleanup_path"
  found="$(find "$cleanup_path" -type f -name uv -perm -u+x | head -n 1)"
  test -n "$found"
  install -o root -g root -m 0755 "$found" "$uv_bin"
  printf '%s\n' "$uv_sha" > "$uv_marker"
  chmod 0444 "$uv_marker"
  rm -rf "$cleanup_path"
  cleanup_path=""
fi

progress "cosign"
cosign=/usr/local/libexec/potbot-cosign
if [ ! -x "$cosign" ] || [ "$(sha256sum "$cosign" | awk '{print $1}')" != "$cosign_sha" ]; then
  cleanup_path="$(mktemp /var/tmp/potbot-cosign.XXXXXX)"
  curl --proto '=https' --tlsv1.2 --fail --location --silent --show-error \
    "$cosign_url" -o "$cleanup_path"
  test "$(sha256sum "$cleanup_path" | awk '{print $1}')" = "$cosign_sha"
  install -o root -g root -m 0755 "$cleanup_path" "$cosign"
  rm -f "$cleanup_path"
  cleanup_path=""
fi

progress "source-staging"
source_root="/var/lib/potbot/core-source/$source_sha"
marker="$source_root/.potbot-source-sha256"
if [ -e "$source_root" ] && [ ! -f "$marker" ]; then
  echo "Existing core source needs reconciliation" >&2
  exit 20
fi
if [ ! -f "$marker" ]; then
  pending="/var/lib/potbot/core-source/.${source_sha}.pending"
  rm -rf "$pending"
  install -d -m 0755 -o root -g root "$pending"
  /usr/bin/python3.12 - "$bundle" "$pending" <<'PY'
import pathlib, sys, tarfile
archive = pathlib.Path(sys.argv[1])
target = pathlib.Path(sys.argv[2])
with tarfile.open(archive, "r:gz") as tf:
    tf.extractall(target, filter="data")
PY
  printf '%s\n' "$source_sha" > "$pending/.potbot-source-sha256"
  chmod 0444 "$pending/.potbot-source-sha256"
  mv "$pending" "$source_root"
fi
rm -f "$bundle"
test "$(cat "$marker")" = "$source_sha"

progress "service-runtime-permissions"
cd "$source_root"
service_gid="$(id -g synoperator)"
test "$service_gid" -gt 0
export UV_PROJECT_ENVIRONMENT="$source_root/.venv"
if [ -e "$UV_PROJECT_ENVIRONMENT" ]; then
  if (
    [ -L "$UV_PROJECT_ENVIRONMENT" ] ||
    [ -L "$UV_PROJECT_ENVIRONMENT/bin/python" ] ||
    [ ! -f "$UV_PROJECT_ENVIRONMENT/pyvenv.cfg" ] ||
    [ "$(stat -c %g "$UV_PROJECT_ENVIRONMENT")" -ne "$service_gid" ]
  ); then
    echo "Existing generated core venv requires explicit reconciliation; not removed" >&2
    exit 32
  fi
fi
find "$source_root" -path "$UV_PROJECT_ENVIRONMENT" -prune -o -exec chgrp "$service_gid" {} +
find "$source_root" -path "$UV_PROJECT_ENVIRONMENT" -prune -o -exec chmod u+rwX,g+rX,g-w,o-rwx {} +
find "$source_root" -path "$UV_PROJECT_ENVIRONMENT" -prune -o -type d -exec chmod g+s {} +

progress "core-storage-preflight"
/usr/bin/python3.12 -I -B "$source_root/src/potbot/syn_release/core_source_retention.py" \
  --current "$source_sha" --service-gid "$service_gid" --host-free-bytes "$host_free_bytes" >&2

progress "locked-python"
if [ ! -d "$UV_PROJECT_ENVIRONMENT" ]; then
  install -d -m 2750 -o root -g "$service_gid" "$UV_PROJECT_ENVIRONMENT"
  umask 0027
  /usr/bin/python3.12 -m venv --copies "$UV_PROJECT_ENVIRONMENT"
fi
test -f "$UV_PROJECT_ENVIRONMENT/bin/python"
test ! -L "$UV_PROJECT_ENVIRONMENT/bin/python"
umask 0027
"$uv_bin" sync --locked --no-dev --no-editable --link-mode copy \
  --extra web --extra security --extra semantics --extra credentials --extra skills --extra postgres \
  --python "$UV_PROJECT_ENVIRONMENT/bin/python"
test -x "$UV_PROJECT_ENVIRONMENT/bin/python"
test ! -L "$UV_PROJECT_ENVIRONMENT/bin/python"

progress "service-venv-permissions"
chgrp -hR "$service_gid" "$UV_PROJECT_ENVIRONMENT"
chmod -R u+rwX,g+rX,g-w,o-rwx "$UV_PROJECT_ENVIRONMENT"
find "$UV_PROJECT_ENVIRONMENT" -type d -exec chmod g+s {} +
test -z "$(find "$UV_PROJECT_ENVIRONMENT" ! -group "$service_gid" -print -quit)"

progress "service-runtime-probe"
/usr/sbin/runuser -u synoperator -- \
  "$source_root/.venv/bin/python" -I -B -c \
  'import psycopg; from psycopg import pq; assert pq.version() > 0; import potbot.tools.scoped_provision; import potbot.tools.scoped_launcher; import potbot.tools.ai_workspace_operator; from potbot.context.operator_bootstrap import default_context_manager'
/usr/bin/python3.12 -I -B -c \
  'import importlib.metadata; import dbus_next; assert importlib.metadata.version("dbus-next") == "0.2.3"'
/usr/sbin/runuser -u synoperator -- \
  /usr/bin/python3.12 -I -B -c \
  'import sys; sys.path.insert(0, sys.argv[1]); from potbot.syn_release.secret_service_proxy import _build_interfaces; _build_interfaces()' \
  "$source_root/src"

progress "complete"
printf '%s\n' "$source_root/.venv/bin/python"
trap - 0
"""


_WSL_FILE_RECEIVER = r"""
import hashlib, os, pathlib, sys
target = pathlib.Path(sys.argv[1])
limit = int(sys.argv[2])
expected = sys.argv[3]
if (
    not target.is_absolute()
    or ".." in target.parts
    or limit <= 0
    or len(expected) != 64
    or any(c not in "0123456789abcdef" for c in expected)
):
    raise SystemExit(64)
parent = target.parent
parent.mkdir(mode=0o700, parents=True, exist_ok=True)
info = parent.stat()
if (
    parent.is_symlink()
    or parent.resolve(strict=True) != parent
    or info.st_uid != 0
    or info.st_mode & 0o022
    or target.is_symlink()
):
    raise SystemExit(65)
payload = sys.stdin.buffer.read(limit + 1)
if len(payload) > limit or hashlib.sha256(payload).hexdigest() != expected:
    raise SystemExit(66)
temporary = target.with_name("." + target.name + ".pending")
try:
    temporary.unlink(missing_ok=True)
    fd = os.open(
        temporary,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
    )
    with os.fdopen(fd, "wb") as output:
        output.write(payload)
        output.flush()
        os.fsync(output.fileno())
    os.chown(temporary, 0, 0)
    os.chmod(temporary, 0o600)
    os.replace(temporary, target)
finally:
    temporary.unlink(missing_ok=True)
"""


def _copy_private_file_to_wsl(
    manager: WslOperatorHost,
    source: Path,
    target: str,
    *,
    limit: int,
) -> None:
    from potbot.syn_release.host import DISTRO, windows_environment

    if (
        not source.is_file()
        or source.is_symlink()
        or not target.startswith("/var/lib/potbot/bootstrap/")
        or "\x00" in target
    ):
        raise CapabilityUnavailableError("WSL private bootstrap transfer is invalid")
    payload = source.read_bytes()
    if len(payload) > limit:
        raise CapabilityUnavailableError("WSL private bootstrap transfer exceeds its bound")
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
            _WSL_FILE_RECEIVER,
            target,
            str(limit),
            expected,
        ],
        input=payload,
        capture_output=True,
        timeout=300,
        check=False,
        env=windows_environment(),
    )
    if len(result.stdout) + len(result.stderr) > _MAX_WSL_TRANSFER_OUTPUT:
        raise CapabilityUnavailableError("WSL bootstrap transfer diagnostics exceeded their bound")
    if result.returncode:
        raise CapabilityUnavailableError("WSL private bootstrap transfer failed")


@dataclass(frozen=True)
class WindowsCoreRuntime:
    command: tuple[str, ...]
    environment: dict[str, str]


def _supervisor_command(
    python: str, state: str, native_owner: tuple[str, str] | None = None
) -> tuple[str, ...]:
    result = (
        sys.executable,
        "-I",
        "-B",
        "-m",
        "potbot.windows_core_runtime",
        "supervise",
        "--python",
        python,
        "--state",
        state,
    )
    if native_owner is not None:
        workspace, principal = (str(UUID(x)) for x in native_owner)
        result += ("--native-owner-workspace", workspace, "--native-owner-principal", principal)
    return result


def _source_files(root: Path) -> list[Path]:
    files: list[Path] = []
    total = 0
    for name in _SOURCE_TOP:
        selected = root / name
        if not selected.exists():
            if name == "vocab":
                continue
            raise CapabilityUnavailableError(f"Core runtime source is missing: {name}")
        candidates = [selected] if selected.is_file() else selected.rglob("*")
        for path in candidates:
            relative = path.relative_to(root)
            if any(part in _SKIP_NAMES for part in relative.parts):
                continue
            if path.is_symlink():
                raise CapabilityUnavailableError("Core runtime source contains a symbolic link")
            if not path.is_file():
                continue
            size = path.stat().st_size
            total += size
            if total > _MAX_SOURCE_BYTES:
                raise CapabilityUnavailableError("Core runtime source bundle exceeds its bound")
            files.append(path)
    return sorted(set(files), key=lambda p: p.as_posix())


def _source_payload(root: Path, path: Path) -> bytes:
    payload = path.read_bytes()
    relative = path.relative_to(root).as_posix()
    prefix = "src/potbot/tools/agent_skeleton/"
    if relative.startswith(prefix) and relative != prefix + ".gitattributes":
        from potbot.tools.agent_skeleton import canonical_skeleton_source

        return canonical_skeleton_source(relative.removeprefix(prefix), payload)
    return payload


def _source_digest(root: Path, files: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in files:
        relative = path.relative_to(root).as_posix().encode("utf-8")
        payload = _source_payload(root, path)
        mode = stat.S_IMODE(path.stat().st_mode)
        digest.update(len(relative).to_bytes(4, "big"))
        digest.update(relative)
        digest.update(mode.to_bytes(4, "big"))
        digest.update(len(payload).to_bytes(8, "big"))
        digest.update(payload)
    return digest.hexdigest()


def _write_bundle(root: Path, files: list[Path], target: Path) -> None:
    if target.is_symlink():
        raise CapabilityUnavailableError("Core runtime staging archive is redirected")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".pending")
    temporary.unlink(missing_ok=True)
    with tarfile.open(temporary, "w:gz", format=tarfile.PAX_FORMAT) as archive:
        for path in files:
            relative = path.relative_to(root).as_posix()
            payload = _source_payload(root, path)
            info = tarfile.TarInfo(relative)
            info.size = len(payload)
            info.mode = stat.S_IMODE(path.stat().st_mode) & 0o755 or 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            info.mtime = 0
            archive.addfile(info, io.BytesIO(payload))
    os.replace(temporary, target)


def _stream_process(
    argv: list[str],
    *,
    timeout: int,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    process = subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=env,
    )
    assert process.stdout is not None and process.stderr is not None
    captured: dict[str, deque[tuple[str, int]]] = {"stdout": deque(), "stderr": deque()}
    live: Queue[tuple[str, str]] = Queue(maxsize=128)
    failures: Queue[str] = Queue()

    def pump(name: str, stream: TextIO) -> None:
        tail = captured[name]
        size = 0
        try:
            with stream:
                while line := stream.readline(8192):
                    count = len(line.encode("utf-8"))
                    tail.append((line, count))
                    size += count
                    while size > _MAX_PROCESS_LOG_BYTES:
                        size -= tail.popleft()[1]
                    try:
                        live.put_nowait((name, line))
                    except Full:
                        # A slow console or redirected logfile cannot withhold the receipt.
                        pass
        except (OSError, ValueError):
            failures.put(name)

    threads = (
        threading.Thread(target=pump, args=("stdout", process.stdout), daemon=True),
        threading.Thread(target=pump, args=("stderr", process.stderr), daemon=True),
    )
    sinks: dict[str, TextIO | None] = {"stdout": sys.stdout, "stderr": sys.stderr}
    deadline = time.monotonic() + timeout
    try:
        for thread in threads:
            thread.start()
        while (
            process.poll() is None
            or any(thread.is_alive() for thread in threads)
            or not live.empty()
        ):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(argv, timeout)
            try:
                name, line = live.get(timeout=min(0.1, remaining))
            except Empty:
                continue
            sink = sinks[name]
            if sink is not None:
                try:
                    print(line, end="", file=sink, flush=True)
                except (OSError, ValueError):
                    sinks[name] = None
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
    if not failures.empty():
        raise CapabilityUnavailableError("Managed WSL process output could not be collected")
    return_code = process.poll()
    assert return_code is not None
    return subprocess.CompletedProcess(
        argv,
        return_code,
        stdout="".join(line for line, _ in captured["stdout"]),
        stderr="".join(line for line, _ in captured["stderr"]),
    )


def _write_process_log(root: Path, name: str, result: subprocess.CompletedProcess[str]) -> Path:
    directory = root / ".potbot" / "service"
    if directory.exists() and directory.is_symlink():
        raise CapabilityUnavailableError("Core runtime service log directory is redirected")
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / name
    if target.is_symlink():
        raise CapabilityUnavailableError("Core runtime diagnostic log is redirected")
    payload = (
        f"return_code={result.returncode}\n"
        f"--- stdout ---\n{result.stdout or ''}\n"
        f"--- stderr ---\n{result.stderr or ''}\n"
    ).encode("utf-8", errors="replace")
    if len(payload) > _MAX_PROCESS_LOG_BYTES:
        prefix = b"[older diagnostic output truncated]\n"
        payload = prefix + payload[-(_MAX_PROCESS_LOG_BYTES - len(prefix)) :]
    temporary = target.with_name("." + target.name + ".pending")
    temporary.unlink(missing_ok=True)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def _failed_bootstrap_stage(stderr: str) -> str:
    matches = _BOOTSTRAP_FAILED_STAGE.findall(stderr)
    return matches[-1] if matches else "unknown"


def _failed_qualification_stage(stderr: str) -> str:
    matches = _QUALIFICATION_STAGE.findall(stderr)
    return matches[-1] if matches else "unknown"


def _ensure_required_wsl_kernel(manager: WslOperatorHost) -> None:
    """Boot the owned WSL runtime on Potbot's signed TASKSTATS kernel."""
    from potbot.syn_release.host import DISTRO, run_host
    from potbot.wsl_kernel import download_bundle, verify_bundle
    from potbot.wsl_kernel_activation import WslKernelActivation

    current = run_host(manager.command("/usr/bin/uname", ["-r"]), timeout=120).strip()
    if not current or "\n" in current or "\r" in current:
        raise CapabilityUnavailableError("Managed WSL kernel identity is invalid")
    if current == WSL_KERNEL_RELEASE:
        return

    # Kernel selection is global to the WSL2 VM. Stop only Potbot's owned distro;
    # WslKernelActivation will refuse to proceed if any unrelated distro remains
    # active rather than silently terminating somebody else's work.
    run_host([manager.wsl, "--terminate", DISTRO], timeout=90)

    release_root = manager.root / "wsl-kernel-release"
    release_root.mkdir(parents=True, exist_ok=True)
    bundle = release_root / WSL_KERNEL_MANIFEST_SHA256
    if bundle.exists() or bundle.is_symlink():
        verify_bundle(
            bundle,
            manifest_sha256=WSL_KERNEL_MANIFEST_SHA256,
            public_key=WSL_KERNEL_PUBLIC_KEY,
        )
    else:
        download_bundle(
            bundle,
            tag=WSL_KERNEL_TAG,
            kernel_release=WSL_KERNEL_RELEASE,
            archive_sha256=WSL_KERNEL_ARCHIVE_SHA256,
            manifest_sha256=WSL_KERNEL_MANIFEST_SHA256,
            public_key=WSL_KERNEL_PUBLIC_KEY,
        )

    activated = WslKernelActivation(manager).activate(
        bundle,
        manifest_sha256=WSL_KERNEL_MANIFEST_SHA256,
        public_key=WSL_KERNEL_PUBLIC_KEY,
    )
    if (
        activated.get("activation") != "boot_verified"
        or activated.get("kernel_release") != WSL_KERNEL_RELEASE
    ):
        raise CapabilityUnavailableError("Managed WSL TASKSTATS kernel did not verify after boot")

    # Activation intentionally terminates the probe distro after boot evidence.
    # The next owned WSL command boots it again. Do not start a Linux credential
    # service here: Windows operator custody remains in the DPAPI host broker.


def _head(root: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    value = result.stdout.strip()
    if result.returncode or _COMMIT.fullmatch(value) is None:
        raise CapabilityUnavailableError("Current Potbot Git commit could not be identified")
    return value


def _sandbox_image_source(root: Path) -> str:
    # The publishing workflow uses the main push SHA, including merge commits.
    # Follow mainline history so a PR-only commit cannot supply the image tag.
    result = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "log",
            "--first-parent",
            "-1",
            "--format=%H",
            "--",
            *_SANDBOX_IMAGE_INPUTS,
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    value = result.stdout.strip()
    if result.returncode or _COMMIT.fullmatch(value) is None:
        raise CapabilityUnavailableError(
            "Sandbox image source commit could not be identified from Git history"
        )
    return value


def _runtime_secret_environment(token: str, application_dsn: str) -> dict[str, str]:
    if not isinstance(token, str) or not 32 <= len(token) <= 4096 or "\n" in token or "\r" in token:
        raise StateMismatchError("Xpra bridge token is invalid")
    if (
        not isinstance(application_dsn, str)
        or not application_dsn
        or len(application_dsn) > 4096
        or "\x00" in application_dsn
        or "\n" in application_dsn
        or "\r" in application_dsn
    ):
        raise StateMismatchError("Restricted PostgreSQL application credential is invalid")
    from potbot.syn_release.host import windows_environment

    env = windows_environment()
    env.update(
        {
            "POTBOT_XPRA_BRIDGE_TOKEN": token,
            "POTBOT_DSN": application_dsn,
            "POTBOT_NON_INTERACTIVE": "1",
        }
    )
    return env


def _wsl_environment(
    custody_environment: dict[str, str], token: str, application_dsn: str
) -> dict[str, str]:
    from potbot.syn_release.host import windows_environment
    from potbot.syn_release.windows_custody import CUSTODY_ENVIRONMENT, REQUIRED_MARKER

    # wsl.exe gets only the Windows variables it needs to launch. Linux
    # receives the explicit capability allowlist below, never Windows PATH.
    env = windows_environment()
    runtime = _runtime_secret_environment(token, application_dsn)
    for name in (*CUSTODY_ENVIRONMENT, REQUIRED_MARKER):
        value = custody_environment.get(name)
        if not value:
            raise StateMismatchError("Parent keystore session is incomplete")
        env[name] = value
    for name in ("POTBOT_XPRA_BRIDGE_TOKEN", "POTBOT_DSN", "POTBOT_NON_INTERACTIVE"):
        env[name] = runtime[name]
    env["WSLENV"] = ":".join(
        name + "/u"
        for name in (
            *CUSTODY_ENVIRONMENT,
            REQUIRED_MARKER,
            "POTBOT_XPRA_BRIDGE_TOKEN",
            "POTBOT_DSN",
            "POTBOT_NON_INTERACTIVE",
        )
    )
    return env


@contextmanager
def _windows_database_connection(
    manager: WslOperatorHost,
    custody: dict[str, str],
    application_dsn: str,
) -> Iterator[str]:
    """Keep the native database on loopback while admitting its WSL operator."""
    from potbot.syn_release.custody_firewall import ensure_custody_firewall
    from potbot.syn_release.windows_custody import (
        _process_creation_filetime,
        _tcp_via_wsl,
        _wsl_network_identity,
    )
    from potbot.wsl_postgres import PostgresRelay, managed_loopback_target, rewrite_for_relay

    last_stage = "database-prepare"

    def stage(value: str) -> None:
        nonlocal last_stage
        last_stage = value
        print("POTBOT_CORE_STAGE=" + value, flush=True)

    stage("database-prepare")
    with ExitStack() as resources:
        try:
            target = managed_loopback_target(application_dsn, root=project_root())
            dsn = application_dsn
            if target is not None:
                host, guest = _wsl_network_identity(manager)
                if host != custody.get("POTBOT_PARENT_KEYSTORE_HOST"):
                    raise StateMismatchError(
                        "Managed WSL network changed during database preparation"
                    )
                relay = resources.enter_context(PostgresRelay(host, guest, target=target))
                ensure_custody_firewall(
                    manager,
                    python=Path(sys.executable),
                    host=host,
                    guest=guest,
                    port=relay.port,
                    authority_pid=os.getpid(),
                    controller_created=_process_creation_filetime(),
                    tcp_probe=lambda: _tcp_via_wsl(manager, host, relay.port),
                    stage=stage,
                    purpose="database",
                )
                dsn = rewrite_for_relay(application_dsn, host, relay.port)
            # Remote databases retain their exact connection options and do
            # not need a Windows loopback relay or a local firewall exception.
        except (DomainError, OSError, ValueError):
            if last_stage not in {"database-firewall-declined", "database-firewall-failed"}:
                stage("database-failed")
            raise
        # Failures inside the guest-launch body keep their own stage. The relay
        # stays open until that body's shutdown and wait have completed.
        yield dsn


_DATABASE_PROBE = r"""import json, os, re, sys
try:
    import psycopg
    with psycopg.connect(
        os.environ['POTBOT_DSN'], connect_timeout=5,
        options='-c statement_timeout=5000 -c lock_timeout=1000',
    ) as connection:
        if connection.execute('SELECT 1').fetchone() != (1,):
            raise RuntimeError('unexpected probe result')
    print(json.dumps({'ready': True}))
except Exception as error:
    name = type(error).__name__
    name = name if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,95}', name) else 'Exception'
    state = getattr(error, 'sqlstate', None)
    state = state if isinstance(state, str) and re.fullmatch(r'[0-9A-Z]{5}', state) else None
    print(json.dumps({'ready': False, 'error_type': name, 'sqlstate': state}))
    sys.exit(1)
"""


def _probe_wsl_database(
    manager: WslOperatorHost,
    python: str,
    environment: dict[str, str],
) -> None:
    """Verify the actual guest login without printing its connection string."""
    print("POTBOT_CORE_STAGE=database-health", flush=True)
    try:
        result = subprocess.run(
            manager.command(python, ["-I", "-B", "-c", _DATABASE_PROBE]),
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            # Guest Python startup is separate from the database login bound.
            timeout=60,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        record = json.loads(result.stdout) if len(result.stdout) <= 4096 else None
        if result.returncode == 0 and record == {"ready": True}:
            print("POTBOT_CORE_STAGE=database-ready", flush=True)
            return
    except subprocess.TimeoutExpired:
        # Let the existing bounded Xpra restart policy recover a stalled guest.
        print("POTBOT_CORE_STAGE=runtime-failed", flush=True)
        raise CapabilityUnavailableError(
            "Managed WSL application database probe timed out"
        ) from None
    except (OSError, ValueError):
        record = None
    detail = ""
    if isinstance(record, dict):
        name = record.get("error_type")
        if isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,95}", name):
            detail = " (" + name
            state = record.get("sqlstate")
            if isinstance(state, str) and re.fullmatch(r"[0-9A-Z]{5}", state):
                detail += ", SQLSTATE " + state
            detail += ")"
    print("POTBOT_CORE_STAGE=database-failed", flush=True)
    raise CapabilityUnavailableError(
        "Managed WSL cannot authenticate to the application database"
        + detail
        + "; inspect the Windows PostgreSQL log and configured application connection"
    )


def _supervise_windows_core_runtime(
    python: str, state: str, native_owner: tuple[str, str] | None = None
) -> int:
    if os.name != "nt":
        raise CapabilityUnavailableError("Windows core runtime supervisor requires Windows")
    if not python.startswith("/") or not state.startswith("/home/synoperator/"):
        raise StateMismatchError("Managed WSL core runtime command escaped its owned paths")
    token = os.environ.get("POTBOT_XPRA_BRIDGE_TOKEN", "")
    application_dsn = os.environ.get("POTBOT_DSN", "")
    from potbot.syn_release.host import WslOperatorHost

    manager = WslOperatorHost()
    with _keep_guest_running(manager):
        return _run_owned_core(
            manager, python, state, token, application_dsn, native_owner=native_owner
        )


@contextmanager
def _keep_guest_running(manager: WslOperatorHost) -> Iterator[None]:
    """Bridge gaps between short WSL commands while Windows prepares custody.

    WSL can shut down an idle guest even while systemd units are starting.
    EOF releases this unprivileged process even if the supervisor crashes.
    """
    from potbot.syn_release.host import windows_environment

    keeper = subprocess.Popen(
        manager.command("/usr/bin/cat", []),
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=windows_environment(),
    )
    try:
        if keeper.poll() is not None:
            raise CapabilityUnavailableError("Managed WSL session exited during startup")
        yield
    finally:
        if keeper.stdin is not None:
            keeper.stdin.close()
        try:
            keeper.wait(timeout=10)
        except subprocess.TimeoutExpired:
            keeper.kill()
            keeper.wait(timeout=5)


@contextmanager
def _managed_native_owner_broker(
    manager: WslOperatorHost, python: str, native_owner: tuple[str, str] | None, key: str | None
) -> Iterator[str | None]:
    if native_owner is None:
        yield None
        return
    from potbot.syn_release.host import OPERATOR_USER, windows_environment

    workspace, principal = (UUID(x) for x in native_owner)
    if (
        not re.fullmatch(r"/var/lib/potbot/core-source/[a-f0-9]{64}/\.venv/bin/python", python)
        or not key
        or not re.fullmatch(r"[A-Za-z0-9_-]{43,128}", key)
    ):
        raise StateMismatchError("Managed native owner startup identity unavailable")
    arguments = [
        "-I",
        "-B",
        "-m",
        "potbot.tools.managed_native_owner_broker",
        "--workspace-id",
        str(workspace),
        "--principal-id",
        str(principal),
    ]
    # manager.command verifies the exact owned distribution registration.
    # Elevate only this fixed broker entry point, not an arbitrary program.
    command = manager.command(python, arguments)
    index = command.index("--user") + 1
    if command[index] != OPERATOR_USER:
        raise StateMismatchError("Unexpected WSL controller identity")
    command[index] = "root"
    env = windows_environment()
    env.pop("WSLENV", None)
    env = {k: v for k, v in env.items() if not k.startswith("POTBOT_")}
    process = None
    ready = False
    try:
        try:
            process = subprocess.Popen(
                command,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(key.encode("ascii") + b"\n")
            process.stdin.flush()
        except OSError:
            # Missing/denied policy may close stdin before the first write.
            print(
                "[Potbot startup] Native owner broker unavailable; ordinary Xpra remains available.",
                flush=True,
            )
            yield None
            return
        lines: Queue[bytes] = Queue(maxsize=1)

        def read_ready():
            try:
                lines.put_nowait(process.stdout.readline(128))
            except (OSError, Full):
                pass

        threading.Thread(target=read_ready, daemon=True).start()
        try:
            ready = (
                lines.get(timeout=20).strip() == b"POTBOT_NATIVE_OWNER_BROKER_READY"
                and process.poll() is None
            )
        except Empty:
            pass
        if not ready:
            if process.stdin is not None:
                try:
                    process.stdin.close()
                except OSError:
                    pass
            print(
                "[Potbot startup] Native owner broker unavailable; ordinary Xpra remains available.",
                flush=True,
            )
        else:
            print("[Potbot startup] Qualified native owner broker listening.", flush=True)
        yield (
            f"/run/potbot-native-owner-{workspace.hex}/controller/controller.sock"
            if ready
            else None
        )
    finally:
        if process is not None:
            if process.stdin is not None:
                try:
                    process.stdin.close()
                except OSError:
                    pass
            try:
                process.wait(timeout=25)
            except subprocess.TimeoutExpired:
                # Do not kill a root broker with unconfirmed browser retirement.
                print(
                    "[Potbot startup] Native owner broker retirement pending; recovery required.",
                    flush=True,
                )
            if process.stdout is not None:
                process.stdout.close()


def _run_owned_core(
    manager: WslOperatorHost,
    python: str,
    state: str,
    token: str,
    application_dsn: str,
    *,
    native_owner: tuple[str, str] | None = None,
) -> int:
    from potbot.syn_release.windows_custody import windows_host_custody

    with windows_host_custody(manager) as custody_environment:
        with _windows_database_connection(manager, custody_environment, application_dsn) as dsn:
            environment = _wsl_environment(custody_environment, token, dsn)
            _probe_wsl_database(manager, python, environment)
            approval_key = os.environ.get("POTBOT_XPRA_APPROVAL_KEY")
            if approval_key:
                environment["POTBOT_XPRA_APPROVAL_KEY"] = approval_key
                environment["WSLENV"] += ":POTBOT_XPRA_APPROVAL_KEY/u"
            with _managed_native_owner_broker(
                manager, python, native_owner, approval_key
            ) as broker_socket:
                if broker_socket is not None:
                    environment["POTBOT_NATIVE_OWNER_SOCKET"] = broker_socket
                    environment["WSLENV"] += ":POTBOT_NATIVE_OWNER_SOCKET/u"
                print("POTBOT_CORE_STAGE=wsl-launch", flush=True)
                process = subprocess.Popen(
                    manager.command(
                        python,
                        [
                            "-I",
                            "-B",
                            "-m",
                            "potbot.wsl_core_runtime",
                            "run",
                            "--state",
                            state,
                            "--parent-stdin",
                        ],
                    ),
                    env=environment,
                    stdin=subprocess.PIPE,
                )
                try:
                    # This pipe carries no requests, credentials or other payload.
                    # Its closure tells the guest to stop its children. Keep the
                    # database relay and custody alive until that cleanup finishes.
                    return process.wait()
                finally:
                    if process.stdin is not None:
                        process.stdin.close()
                    try:
                        process.wait(timeout=25)
                    except subprocess.TimeoutExpired:
                        process.terminate()
                        process.wait(timeout=5)


def _owned_distribution_running(manager: WslOperatorHost) -> bool:
    from potbot.syn_release.host import DISTRO, _registered_distro, run_host

    # An absent or replaced registration is not evidence of a cold stop.
    record = manager._read_receipt()
    if record.get("state") != "ready" or not record.get("registration_id"):
        raise StateMismatchError("Managed WSL ownership is not ready for a cold-stop check")
    registration = manager._require_registration(_registered_distro(), record)
    registered = run_host([manager.wsl, "--list", "--quiet"], timeout=15)
    output = run_host([manager.wsl, "--list", "--running", "--quiet"], timeout=15)
    after = manager._read_receipt()
    if after.get("state") != "ready" or after.get("registration_id") != record["registration_id"]:
        raise StateMismatchError("Managed WSL ownership changed during status check")
    if manager._require_registration(_registered_distro(), after) != registration:
        raise StateMismatchError("Managed WSL registration changed during status check")

    def names(value: str) -> set[str]:
        return {
            line.strip().lstrip("\ufeff").casefold()
            for line in value.splitlines()
            if line.strip().lstrip("\ufeff")
        }

    known, running = names(registered), names(output)
    # Never interpret an error or informational message as an empty runtime.
    if DISTRO.casefold() not in known or not running <= known:
        raise CapabilityUnavailableError("Cannot verify the owned WSL distribution is stopped")
    return DISTRO.casefold() in running


def _stop_owned_distribution(manager: WslOperatorHost) -> bool:
    """Stop only the registration proved by Potbot's existing host receipt.

    Callers must first stop the Windows supervisor while holding the start/stop
    exclusion. wsl.exe's process lifetime alone does not own Linux descendants.
    This final shutdown also covers an older runtime without a lifetime pipe.
    """
    from potbot.syn_release.host import DISTRO, _registered_distro, run_host

    registration = _registered_distro()
    if not (manager.receipt.exists() or manager.receipt.is_symlink()):
        if registration is not None:
            raise StateMismatchError(
                "Refusing to stop the named WSL distribution without a Potbot ownership receipt"
            )
        return False
    record = manager._read_receipt()
    if registration is None:
        # No Linux processes can belong to an unregistered distribution. Do not
        # create or repair an installation just to stop it.
        return False
    manager._require_registration(registration, record)

    def running() -> bool:
        output = run_host([manager.wsl, "--list", "--running", "--quiet"], timeout=15)
        names = {line.strip().lstrip("\ufeff").casefold() for line in output.splitlines()}
        return DISTRO.casefold() in names

    if not running():
        return False
    if record["state"] == "ready":
        # The EOF watcher normally reaps the guest children first. Wait for its
        # flock to be released before terminating the remaining distro services.
        # Older runtimes have no flock and are handled by the verified terminate.
        quiet_probe = """import fcntl, os, time
path = '/run/user/' + str(os.geteuid()) + '/potbot-core-runtime.lock'
try:
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
except FileNotFoundError:
    print('legacy')
else:
    deadline = time.monotonic() + 25
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            print('quiet')
            break
        except BlockingIOError:
            if time.monotonic() >= deadline:
                print('busy')
                break
            time.sleep(0.1)
    os.close(fd)
"""
        try:
            run_host(
                manager.command("/usr/bin/python3.12", ["-I", "-B", "-c", quiet_probe]),
                timeout=30,
            )
        except CapabilityUnavailableError:
            # A half-prepared or already-exiting guest may not run the probe.
            # Ownership was verified above, so a bounded final stop is valid.
            pass
    run_host([manager.wsl, "--terminate", DISTRO], timeout=60)
    deadline = time.monotonic() + 15
    while running():
        if time.monotonic() >= deadline:
            raise CapabilityUnavailableError(
                "The owned Potbot WSL distribution is still running; shutdown is incomplete"
            )
        time.sleep(0.25)
    return True


def stop_owned_windows_runtime() -> bool:
    """Idempotent shutdown of the owned guest; never install or unregister it."""
    if os.name != "nt":
        return False
    from potbot.syn_release.host import WslOperatorHost

    return _stop_owned_distribution(WslOperatorHost())


def _host_core_storage_headroom(location: Path) -> int:
    """Read actual VHDX storage volume headroom before starting WSL."""
    path = location
    while not path.exists() and path != path.parent:
        path = path.parent
    try:
        free = shutil.disk_usage(path).free
    except OSError as error:
        raise CapabilityUnavailableError("Managed WSL disk headroom is unavailable") from error
    if free < 2**30:
        raise CapabilityUnavailableError(
            "Managed WSL storage has less than 1 GiB host headroom; bootstrap held before WSL startup."
        )
    return free


def prepare_windows_core_runtime(config: ServiceConfig, token: str) -> WindowsCoreRuntime:
    if os.name != "nt":
        raise CapabilityUnavailableError("Windows core runtime handoff requires Windows")
    from potbot.credentials import resolve_postgres_dsn
    from potbot.syn_release.host import DISTRO, WslOperatorHost

    root = project_root()
    files = _source_files(root)
    source_sha = _source_digest(root, files)
    if _HEX.fullmatch(source_sha) is None:
        raise AssertionError("source digest is not canonical")
    image_source = _sandbox_image_source(root)
    manager = WslOperatorHost()
    _host_core_storage_headroom(manager.location)
    if os.environ.get("POTBOT_WSL_MEMORY_DEFAULT") == "1":
        from potbot.syn_release.wsl_memory import prepare_windows_wsl_memory

        memory = prepare_windows_wsl_memory(
            manager, receipt=root / ".potbot/service/wsl-memory.json"
        )
        if memory["configured_ceiling_bytes"] is not None:
            print(
                f"[Potbot startup] WSL memory ceiling: "
                f"{memory['configured_ceiling_bytes'] / 1024**3:.1f} GiB "
                f"({memory['activation']})",
                flush=True,
            )
        else:
            print("[Potbot startup] WSL memory default awaits kernel maintenance", flush=True)
    manager.setup()
    # Observe before the kernel check or bootstrap starts the distro. Never
    # interrupt a running distro just to create a recovery opportunity.
    try:
        cold_xpra_recovery = not _owned_distribution_running(manager)
    except CapabilityUnavailableError:
        # Status unavailable supplies no stop proof; normal admission still applies.
        cold_xpra_recovery = False
    _ensure_required_wsl_kernel(manager)

    staging = manager.root / "core-runtime" / source_sha
    bundle = staging / "source.tar.gz"
    _write_bundle(root, files, bundle)
    native = f"/var/lib/potbot/bootstrap/source-{source_sha}.tar.gz"
    _copy_private_file_to_wsl(
        manager,
        bundle,
        native,
        limit=_MAX_SOURCE_BYTES,
    )

    host_free_bytes = _host_core_storage_headroom(manager.location)
    root_command = [
        manager.wsl,
        "--distribution",
        DISTRO,
        "--user",
        "root",
        "--cd",
        "/",
        "--exec",
        "/bin/sh",
        "-c",
        _ROOT_BOOTSTRAP,
        "potbot-core",
        native,
        source_sha,
        UV_URL,
        UV_SHA256,
        COSIGN_URL,
        COSIGN_SHA256,
        str(host_free_bytes),
    ]
    print("[Potbot startup] WSL bootstrap: preparing the managed Linux runtime", flush=True)
    result = _stream_process(
        root_command,
        timeout=1800,
        env={**os.environ, "PATH": os.environ.get("PATH", "")},
    )
    bootstrap_log = _write_process_log(root, "wsl-core-bootstrap.log", result)
    if result.returncode:
        stage = _failed_bootstrap_stage(result.stderr or "")
        raise CapabilityUnavailableError(
            f"Managed WSL core bootstrap failed during {stage}; inspect {bootstrap_log}"
        )
    python = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    expected = f"/var/lib/potbot/core-source/{source_sha}/.venv/bin/python"
    if python != expected:
        raise CapabilityUnavailableError("Managed WSL core Python did not confirm its identity")

    print(
        "[Potbot startup] WSL qualification: validating launcher, sandbox image and workspace",
        flush=True,
    )
    print(
        f"[Potbot startup] Sandbox image source commit: {image_source[:12]}",
        flush=True,
    )
    prepare = _stream_process(
        [
            manager.wsl,
            "--distribution",
            DISTRO,
            "--user",
            "root",
            "--cd",
            "/",
            "--exec",
            python,
            "-I",
            "-B",
            "-m",
            "potbot.wsl_core_runtime",
            "prepare",
            "--workspace-id",
            config.workspace_id,
            "--principal-id",
            config.principal_id,
            "--schema",
            config.schema,
            "--source-root",
            f"/var/lib/potbot/core-source/{source_sha}",
            "--source-sha256",
            source_sha,
            "--consumer-commit",
            _head(root),
            "--image-source",
            image_source,
            *(["--cold-xpra-recovery"] if cold_xpra_recovery else []),
        ],
        timeout=1800,
        env={**os.environ, "PATH": os.environ.get("PATH", "")},
    )
    qualification_log = _write_process_log(root, "wsl-core-qualification.log", prepare)
    if prepare.returncode:
        stage = _failed_qualification_stage(prepare.stderr or "")
        raise CapabilityUnavailableError(
            f"Managed WSL core qualification failed during {stage}; inspect {qualification_log}"
        )
    try:
        import json

        record = json.loads(prepare.stdout.strip().splitlines()[-1])
        state = record["state"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise CapabilityUnavailableError(
            "Managed WSL core runtime returned an invalid receipt"
        ) from None
    if not isinstance(state, str) or not state.startswith("/home/synoperator/"):
        raise CapabilityUnavailableError("Managed WSL core runtime state escaped its private owner")

    application_dsn = resolve_postgres_dsn("application")
    return WindowsCoreRuntime(
        command=_supervisor_command(
            python,
            state,
            (config.workspace_id, config.principal_id) if config.native_owner_browser else None,
        ),
        environment=_runtime_secret_environment(token, application_dsn),
    )


def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    supervise = commands.add_parser("supervise")
    supervise.add_argument("--python", required=True)
    supervise.add_argument("--state", required=True)
    supervise.add_argument("--native-owner-workspace")
    supervise.add_argument("--native-owner-principal")
    args = parser.parse_args(argv)
    try:
        if args.action == "supervise":
            if bool(args.native_owner_workspace) != bool(args.native_owner_principal):
                raise StateMismatchError(
                    "Native owner workspace and principal must be specified together"
                )
            owner = (
                (args.native_owner_workspace, args.native_owner_principal)
                if args.native_owner_workspace
                else None
            )
            return _supervise_windows_core_runtime(args.python, args.state, owner)
    except (DomainError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(
            "Managed WSL startup operation timed out"
            if isinstance(error, subprocess.TimeoutExpired)
            else str(error),
            file=sys.stderr,
            flush=True,
        )
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
