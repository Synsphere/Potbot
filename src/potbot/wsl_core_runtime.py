"""Mandatory Potbot operator/Xpra runtime inside the owned WSL distribution."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pwd
import re
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypedDict
from uuid import UUID

from potbot.core_runtime import UI_BROWSER_ORIGINS
from potbot.domain.errors import (
    CapabilityUnavailableError,
    InvalidInputError,
    ScopeDeniedError,
    StateMismatchError,
)
from potbot.tools.temporary import TemporaryDirectory
from potbot.tools.workspace_concurrency import WorkspaceLeaseLedger
from potbot.tools.xpra_seamless import XPRA_STARTUP_TIMEOUT

IMAGE = "ghcr.io/synsphere/potbot-sandbox"
IMAGE_SIGNER = (
    "https://github.com/Synsphere/Potbot/.github/workflows/sandbox-system-image.yml@refs/heads/main"
)
COSIGN = Path("/usr/local/libexec/potbot-cosign")
SCOPED_SOCKET = Path("/run/potbot-scoped-worker.sock")
MONITOR_ENV = Path("/etc/potbot-scoped-worker/monitor.env")
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_COMMIT = re.compile(r"[0-9a-f]{40}\Z")
_MONITOR_KEYS = {
    "POTBOT_OPERATOR_AUDIT_ROOT",
    "POTBOT_OPERATOR_CGROUP_ROOT",
    "POTBOT_OPERATOR_STRACE",
    "POTBOT_OPERATOR_STRACE_SHA256",
    "POTBOT_OPERATOR_CGROUP_JOIN",
    "POTBOT_OPERATOR_CGROUP_JOIN_SHA256",
}


def _run(
    argv: list[str],
    *,
    timeout: int = 300,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    capture: bool = True,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        check=False,
        timeout=timeout,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )
    if result.returncode:
        raise CapabilityUnavailableError("Required WSL core-runtime command failed")
    return result


def _protected_root(path: Path) -> Path:
    selected = path.resolve(strict=True)
    if selected != path or path.is_symlink() or not path.is_dir():
        raise InvalidInputError("Core source root must be canonical")
    for item in (path, *path.parents):
        info = item.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise InvalidInputError("Core source root must be root-owned and immutable to users")
        if item == Path("/var/lib"):
            break
    return selected


def _ensure_user() -> tuple[pwd.struct_passwd, pwd.struct_passwd]:
    service = pwd.getpwnam("synoperator")
    if service.pw_gid != 69:
        raise CapabilityUnavailableError(
            "Core runtime requires synoperator primary workspace GID 69"
        )
    try:
        auditor = pwd.getpwnam("potbot-auditor")
    except KeyError:
        _run(
            [
                "/usr/sbin/useradd",
                "--system",
                "--user-group",
                "--no-create-home",
                "--shell",
                "/usr/sbin/nologin",
                "potbot-auditor",
            ],
            timeout=30,
        )
        auditor = pwd.getpwnam("potbot-auditor")
    if min(service.pw_uid, service.pw_gid, auditor.pw_uid, auditor.pw_gid) <= 0:
        raise CapabilityUnavailableError("Core runtime requires unprivileged service identities")
    if service.pw_uid == auditor.pw_uid or service.pw_gid == auditor.pw_gid:
        raise CapabilityUnavailableError("Core runtime service and auditor identities must differ")
    return service, auditor


def _retire_legacy_user_service(service: pwd.struct_passwd) -> None:
    """Retire only the standalone API/worker unit in the owned WSL distro."""
    runtime = f"/run/user/{service.pw_uid}"
    command = [
        "/usr/sbin/runuser",
        "-u",
        service.pw_name,
        "--",
        "/usr/bin/env",
        f"XDG_RUNTIME_DIR={runtime}",
        f"DBUS_SESSION_BUS_ADDRESS=unix:path={runtime}/bus",
        "/usr/bin/systemctl",
        "--user",
    ]

    def query() -> dict[str, str]:
        # A cold WSL boot can expose the service identity before its user
        # D-Bus manager accepts calls. Retry only the read-only transport
        # operation; never assume the legacy unit is absent or retry disable.
        transient = {
            "No such file or directory",
            "Connection refused",
            "Connection reset by peer",
            "Transport endpoint is not connected",
            "Connection timed out",
            "No medium found",
            "Host is down",
        }
        query_command = command + [
            "show",
            "potbot.service",
            "--property=LoadState,ActiveState,UnitFileState,FragmentPath,ExecStart",
        ]
        for attempt in range(6):
            try:
                result = subprocess.run(
                    query_command,
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=10,
                    env={**os.environ, "LC_ALL": "C"},
                )
            except subprocess.TimeoutExpired:
                retryable = True
            else:
                fields = dict(
                    line.split("=", 1) for line in result.stdout.splitlines() if "=" in line
                )
                if fields.get("LoadState") == "not-found":
                    return fields
                if not result.returncode and fields.get("LoadState") == "loaded":
                    return fields
                # Ignore no output only for recognized systemctl bus failures.
                # Permission, unknown-unit states and malformed responses fail closed.
                retryable = (
                    bool(result.returncode)
                    and not fields
                    and any(
                        result.stderr.strip() == f"{prefix}: {reason}"
                        for prefix in (
                            "Failed to connect to bus",
                            "Failed to connect to user scope bus",
                        )
                        for reason in transient
                    )
                )
            if not retryable or attempt == 5:
                raise CapabilityUnavailableError("Cannot inspect legacy Potbot user service")
            time.sleep(2)
        raise AssertionError("unreachable legacy service inspection")

    fields = query()
    if fields.get("LoadState") == "not-found":
        return
    if fields.get("ActiveState") == "inactive" and fields.get("UnitFileState") == "disabled":
        return
    expected = Path(service.pw_dir) / ".config/systemd/user/potbot.service"
    if fields.get("FragmentPath") != str(
        expected
    ) or "-m potbot.startup service run" not in fields.get("ExecStart", ""):
        raise CapabilityUnavailableError(
            "Unexpected Potbot user unit; refusing automatic migration"
        )
    _run(command + ["disable", "--now", "potbot.service"], timeout=60)
    fields = query()
    if fields.get("ActiveState") != "inactive" or fields.get("UnitFileState") != "disabled":
        raise CapabilityUnavailableError("Legacy Potbot user service did not stop and disable")
    print(
        "[Potbot WSL] Retired legacy API/worker service; data retained",
        file=sys.stderr,
        flush=True,
    )


def _sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _installed_xpra() -> tuple[Path, str]:
    executable = shutil.which("xpra", path=os.defpath)
    if executable is None:
        raise CapabilityUnavailableError("Managed WSL Xpra executable is missing")
    path = Path(executable).resolve(strict=True)
    if not path.is_file() or any(
        part.stat().st_uid != 0 or part.stat().st_mode & 0o022 for part in (path, *path.parents)
    ):
        raise CapabilityUnavailableError("Managed WSL Xpra executable is not protected")
    return path, _sha(path)


def _ensure_xpra_readonly_registration() -> None:
    # Xpra 6.5.5 registers a pointer callback even when its readonly mode
    # disables the pointer subsystem. Apply the same optional-callback guard
    # as the adjacent bell registration, only to the verified package bytes.
    files = _run(["/usr/bin/dpkg-query", "-L", "xpra-x11"]).stdout.splitlines()
    matches = [Path(name) for name in files if name.endswith("/xpra/x11/server/seamless.py")]
    if len(matches) != 1:
        raise CapabilityUnavailableError("Installed Xpra X11 server module is ambiguous")
    module = matches[0]
    st = module.lstat()
    if (
        not module.is_absolute()
        or not stat.S_ISREG(st.st_mode)
        or module.resolve(strict=True) != module
        or st.st_uid != 0
        or st.st_mode & 0o022
    ):
        raise CapabilityUnavailableError("Installed Xpra X11 server module is not protected")
    original = module.read_bytes()
    broken = b'        window.managed_connect("motion", self._motion_signaled)' + bytes((10,))
    if broken not in original.splitlines(keepends=True):
        return
    digest = hashlib.sha256(original).hexdigest()
    if digest != "9b078c39564195d4aa9da726299d8259ff9b23fbbe78eef1ebb28870e7ebe177":
        raise CapabilityUnavailableError("Xpra readonly compatibility needs a qualified package")
    guarded = b'        if hasattr(self, "_motion_signaled"):' + bytes((10,)) + b"    " + broken

    backup = Path("/var/lib/potbot/xpra-compat")
    _ensure_directory(backup, 0, 0, 0o700)
    previous = backup / (digest + ".py")
    if previous.exists() or previous.is_symlink():
        if previous.is_symlink() or _sha(previous) != digest:
            raise CapabilityUnavailableError("Retained Xpra package backup differs")
    else:
        fd = os.open(previous, os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as writer:
            writer.write(original)
            writer.flush()
            os.fsync(writer.fileno())
    with TemporaryDirectory(prefix=".potbot-xpra-", dir=module.parent) as scratch:
        staged = Path(scratch) / module.name
        payload = original.replace(broken, guarded)
        compile(payload, str(module), "exec")
        staged.write_bytes(payload)
        staged.chmod(stat.S_IMODE(st.st_mode))
        os.chown(staged, st.st_uid, st.st_gid)
        os.replace(staged, module)


def _ensure_x11_socket_directory() -> None:
    target = Path("/tmp/.X11-unix")
    if target.is_symlink():
        raise CapabilityUnavailableError("Managed WSL X11 socket directory is redirected")
    target.mkdir(mode=0o1777, exist_ok=True)
    if not target.is_dir() or target.stat().st_uid != 0:
        raise CapabilityUnavailableError("Managed WSL X11 socket directory is not root-owned")
    if os.statvfs(target).f_flag & os.ST_RDONLY:
        # Preserve WSLg's read-only mount below an overmount in the owned distro.
        _run(["/usr/bin/findmnt", "--mountpoint", str(target)])
        source = Path("/run/potbot-x11")
        _ensure_directory(source, 0, 0, 0o1777)
        _run(["/usr/bin/mount", "--make-private", str(target)])
        _run(["/usr/bin/mount", "--bind", str(source), str(target)])
        if not source.samefile(target):
            raise CapabilityUnavailableError("Managed WSL X11 socket mount was not retained")
    if os.statvfs(target).f_flag & os.ST_RDONLY:
        raise CapabilityUnavailableError("Managed WSL X11 socket directory is read-only")
    if stat.S_IMODE(target.stat().st_mode) != 0o1777:
        os.chmod(target, 0o1777)


def _ensure_scoped_launcher(
    source: Path, python: Path, service: pwd.struct_passwd, auditor: pwd.struct_passwd
) -> None:
    helper_source = source / "native/potbot-cgroup-join/cgroup_join.c"
    if not helper_source.is_file():
        raise CapabilityUnavailableError("Scoped launcher native source is missing")
    target = Path("/usr/local/libexec/potbot-cgroup-join")
    with TemporaryDirectory(prefix="potbot-join-", dir=Path("/var/tmp")) as directory:
        built = Path(directory) / "potbot-cgroup-join"
        _run(
            [
                "/usr/bin/cc",
                "-std=c11",
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-fstack-protector-strong",
                "-D_FORTIFY_SOURCE=2",
                "-o",
                str(built),
                str(helper_source),
            ],
            timeout=60,
        )
        payload = built.read_bytes()
        if not target.exists() or target.read_bytes() != payload:
            temporary = target.with_name(".potbot-cgroup-join.pending")
            temporary.unlink(missing_ok=True)
            temporary.write_bytes(payload)
            os.chown(temporary, 0, 0)
            os.chmod(temporary, 0o755)
            os.replace(temporary, target)
    tracer = Path("/usr/bin/strace").resolve(strict=True)
    from potbot.tools import scoped_provision

    code = scoped_provision.main(
        [
            "install",
            "--service-user",
            service.pw_name,
            "--auditor-user",
            auditor.pw_name,
            "--join",
            str(target),
            "--join-sha256",
            _sha(target),
            "--strace",
            str(tracer),
            "--strace-sha256",
            _sha(tracer),
        ]
    )
    if code:
        raise CapabilityUnavailableError("Scoped worker launcher could not be provisioned")


def _resolve_image_digest(image_source: str, *, variant: str = "system-v1") -> str:
    if _COMMIT.fullmatch(image_source) is None:
        raise InvalidInputError("Sandbox image source commit is invalid")
    from potbot.sandbox_image_selection import SIGNERS

    if variant not in SIGNERS:
        raise InvalidInputError("Sandbox image variant is not supported")
    tag = f"{IMAGE}:{variant}-{image_source}-amd64"
    for attempt in range(120):
        try:
            result = subprocess.run(
                ["/usr/bin/skopeo", "inspect", "docker://" + tag],
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
                env={"PATH": "/usr/sbin:/usr/bin", "LANG": "C"},
            )
        except subprocess.TimeoutExpired:
            result = None
        if result is not None and result.returncode == 0:
            try:
                document = json.loads(result.stdout)
                digest = document["Digest"]
            except (KeyError, TypeError, ValueError):
                raise CapabilityUnavailableError(
                    "Published sandbox image tag returned invalid registry metadata"
                ) from None
            if (
                isinstance(digest, str)
                and digest.startswith("sha256:")
                and _HEX.fullmatch(digest.removeprefix("sha256:")) is not None
            ):
                return digest.removeprefix("sha256:")
            raise CapabilityUnavailableError(
                "Published sandbox image tag returned an invalid digest"
            )
        error = "" if result is None else (result.stderr or "")
        lowered = error.lower()
        if "unauthorized" in lowered or "denied" in lowered:
            raise CapabilityUnavailableError(
                "Synsphere sandbox image is not publicly readable from GHCR"
            )
        if attempt % 6 == 0:
            print(
                f"[Potbot WSL] waiting for signed sandbox image {image_source[:12]}",
                file=sys.stderr,
                flush=True,
            )
        time.sleep(10)
    raise CapabilityUnavailableError(
        "Signed sandbox image for the selected source commit was not published"
    )


def _prepare_image_cache_access(
    image_root: Path,
    rootfs: Path,
    service: pwd.struct_passwd,
) -> None:
    bundle = image_root / "bundle"
    for directory in (image_root, bundle):
        if directory.is_symlink():
            raise CapabilityUnavailableError("Sandbox image cache wrapper is redirected")
        try:
            info = directory.stat()
        except OSError as exc:
            raise CapabilityUnavailableError("Sandbox image cache wrapper is unavailable") from exc
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        ):
            raise CapabilityUnavailableError(
                "Sandbox image cache wrapper has unsafe ownership or permissions"
            )
        os.chown(directory, 0, service.pw_gid)
        os.chmod(directory, 0o750)

    if rootfs.is_symlink():
        raise CapabilityUnavailableError("Sandbox rootfs is redirected")
    try:
        root_info = rootfs.stat()
    except OSError as exc:
        raise CapabilityUnavailableError("Sandbox rootfs is unavailable") from exc
    if (
        not stat.S_ISDIR(root_info.st_mode)
        or root_info.st_uid != 0
        or root_info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        or not root_info.st_mode & stat.S_IXOTH
    ):
        raise CapabilityUnavailableError(
            "Sandbox rootfs root is not safely traversable by the service"
        )


class _ImagePinArguments(TypedDict):
    digest: str
    image_ref: str
    build_commit: str
    platform: str
    rootfs_path: Path
    qualification_sha256: str


def _verify_image(
    source: Path,
    source_sha: str,
    image_source: str,
    service: pwd.struct_passwd,
    *,
    consumer_commit: str,
    variant: str = "system-v1",
    expected_digest: str | None = None,
    cold_start: bool = False,
) -> tuple[Path, dict[str, str]]:
    from potbot.sandbox_image_selection import SIGNERS

    image_digest = (
        _resolve_image_digest(image_source)
        if variant == "system-v1"
        else _resolve_image_digest(image_source, variant=variant)
    )
    if expected_digest is not None and image_digest != expected_digest:
        raise CapabilityUnavailableError("Sandbox image differs from administrator selection")
    ref = f"{IMAGE}@sha256:{image_digest}"
    _run(
        [
            str(COSIGN),
            "verify",
            "--certificate-identity",
            SIGNERS[variant],
            "--certificate-oidc-issuer",
            "https://token.actions.githubusercontent.com",
            ref,
        ],
        timeout=180,
    )
    inspected = json.loads(
        _run(
            ["/usr/bin/skopeo", "inspect", "--config", "docker://" + ref],
            timeout=180,
        ).stdout
    )
    if (
        inspected.get("os") != "linux"
        or inspected.get("architecture") != "amd64"
        or inspected.get("config", {}).get("Labels", {}).get("org.opencontainers.image.revision")
        != image_source
    ):
        raise CapabilityUnavailableError("Published sandbox image identity differs")

    image_root = Path("/var/lib/potbot/core-images") / image_digest
    rootfs = image_root / "bundle/rootfs"
    if not rootfs.is_dir():
        if image_root.exists() or image_root.is_symlink():
            raise CapabilityUnavailableError("Incomplete sandbox image needs reconciliation")
        image_root.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        pending = image_root.parent / (".pending-" + os.urandom(8).hex())
        pending.mkdir(mode=0o700)
        try:
            _run(
                [
                    "/usr/bin/skopeo",
                    "copy",
                    "--format",
                    "oci",
                    "docker://" + ref,
                    f"oci:{pending}/oci:candidate",
                ],
                timeout=600,
            )
            _run(
                [
                    "/usr/bin/umoci",
                    "unpack",
                    "--image",
                    f"{pending}/oci:candidate",
                    str(pending / "bundle"),
                ],
                timeout=600,
            )
            if not (pending / "bundle/rootfs").is_dir():
                raise CapabilityUnavailableError("Sandbox image unpack produced no rootfs")
            os.rename(pending, image_root)
        except BaseException:
            shutil.rmtree(pending, ignore_errors=True)
            raise

    _prepare_image_cache_access(image_root, rootfs, service)

    kernel = os.uname().release
    # Source staging may be identical across commits. The receipt binds both.
    key = hashlib.sha256(
        "\0".join((source_sha, kernel, image_digest, image_source, consumer_commit)).encode()
    ).hexdigest()
    qroot = Path("/var/lib/potbot/core-qualification") / key
    report = qroot / "summary.json"
    in_progress = qroot / ".qualification-in-progress"
    needs_run = not report.is_file()
    if cold_start and needs_run and in_progress.exists():
        from potbot.qualification_recovery import retain_interrupted_probe

        retain_interrupted_probe(qroot, service.pw_uid)
    if in_progress.exists() or in_progress.is_symlink() or (needs_run and qroot.exists()):
        raise CapabilityUnavailableError(
            f"Incomplete core qualification needs reconciliation. Evidence retained under {key}."
        )
    if needs_run:
        qroot.mkdir(mode=0o700, parents=True)
        # An interrupted launcher may still have tracees or a partial report.
        in_progress.touch(mode=0o600, exist_ok=False)
        os.chown(qroot, service.pw_uid, service.pw_gid)
        os.chmod(qroot, 0o700)
        for name, gid, mode in (
            ("home", service.pw_gid, 0o755),
            ("staging", service.pw_gid, 0o755),
            ("models", service.pw_gid, 0o755),
            ("tools", 69, 0o2775),
            ("ai", service.pw_gid, 0o775),
            ("history", service.pw_gid, 0o755),
            ("private", service.pw_gid, 0o700),
            ("audit", service.pw_gid, 0o700),
        ):
            path = qroot / name
            path.mkdir(mode=mode)
            os.chown(path, service.pw_uid, gid)
            os.chmod(path, mode)
        command = [
            "/usr/bin/setpriv",
            "--reuid",
            str(service.pw_uid),
            "--regid",
            str(service.pw_gid),
            "--clear-groups",
            str(source / ".venv/bin/python"),
            "-B",
            "scripts/qualify_published_sandbox_image.py",
            "--rootfs",
            str(rootfs),
            "--scratch",
            str(qroot),
            "--image-digest",
            image_digest,
            "--image-source",
            image_source,
            "--consumer",
            consumer_commit,
            "--report",
            str(report),
        ]
        try:
            monitor_environment = _monitor_environment()
            execution = subprocess.run(
                command,
                timeout=900,
                cwd=source,
                env={
                    **os.environ,
                    **monitor_environment,
                    "HOME": service.pw_dir,
                    "PYTHONNOUSERSITE": "1",
                    "PYTHONPATH": str(source),
                    "POTBOT_OPERATOR_SCOPED_LAUNCHER": str(SCOPED_SOCKET),
                },
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise CapabilityUnavailableError(
                f"Published sandbox image qualification timed out. Evidence retained under {key}."
            ) from None
        if execution.returncode:
            summary: dict[str, object] = {"stage": "unreported"}
            if report.is_file():
                try:
                    failed_report = json.loads(report.read_text(encoding="utf-8"))
                    candidate = failed_report.get("failure_summary")
                    if isinstance(candidate, dict) and isinstance(candidate.get("stage"), str):
                        summary = candidate
                except (OSError, ValueError, TypeError):
                    pass
            print(
                "POTBOT_SANDBOX_FAILURE="
                + json.dumps(
                    {**summary, "qualification_key": key, "scratch_retained": True},
                    sort_keys=True,
                    separators=(",", ":"),
                ),
                file=sys.stderr,
                flush=True,
            )
            stage = str(summary.get("stage", "unreported"))
            raise CapabilityUnavailableError(
                f"Published sandbox image qualification failed during {stage}. "
                f"Evidence retained under {key}."
            )

    document = json.loads(report.read_text(encoding="utf-8"))
    workspace = dict(document.get("workspace_smoke") or {})
    qualification = workspace.pop("receipt_sha256", None)
    calculated = hashlib.sha256(
        json.dumps(workspace, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if (
        document.get("schema") != "potbot.published-image-hosted-smoke/1"
        or document.get("qualified_smoke") is not True
        or document.get("image_digest") != image_digest
        or document.get("image_source_commit") != image_source
        or document.get("consumer_commit") != consumer_commit
        or document.get("kernel_release") != kernel
        or workspace.get("qualified_smoke") is not True
        or workspace.get("image_digest") != image_digest
        or not isinstance(qualification, str)
        or calculated != qualification
    ):
        raise CapabilityUnavailableError("Published sandbox image did not qualify this WSL host")
    if needs_run:
        in_progress.unlink()
    return rootfs, {
        "digest": image_digest,
        "source": image_source,
        "qualification": qualification,
        "report": str(report),
    }


def _ensure_directory(path: Path, uid: int, gid: int, mode: int) -> None:
    if path.is_symlink():
        raise CapabilityUnavailableError("Core runtime directory is redirected")
    path.mkdir(parents=True, exist_ok=True)
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode):
        raise CapabilityUnavailableError("Core runtime path is not a directory")
    os.chown(path, uid, gid)
    os.chmod(path, mode)


def _write_private(path: Path, value: dict[str, Any]) -> None:
    if path.is_symlink():
        raise CapabilityUnavailableError("Core runtime control file is redirected")
    data = (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()
    temporary = path.with_name("." + path.name + ".pending")
    temporary.unlink(missing_ok=True)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as writer:
            writer.write(data)
            writer.flush()
            os.fsync(writer.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _activate_workspace_image_pin(
    ledger: WorkspaceLeaseLedger,
    workspace: UUID,
    *,
    image_digest: str,
    image_source: str,
    rootfs: Path,
    qualification: str,
) -> int:
    """Activate or refresh one exact image binding.

    A live qualification receipt may change without an image change. A newly
    qualified image may also replace the old binding through the host ledger's
    revision CAS and active/indeterminate lease checks.
    """
    image_ref = f"{IMAGE}@sha256:{image_digest}"
    arguments: _ImagePinArguments = {
        "digest": image_digest,
        "image_ref": image_ref,
        "build_commit": image_source,
        "platform": "linux/amd64",
        "rootfs_path": rootfs,
        "qualification_sha256": qualification,
    }
    pin = ledger.image_status(workspace)
    if pin is None:
        return ledger.pin_image(workspace, **arguments)

    immutable = {
        "digest": image_digest,
        "image_ref": image_ref,
        "build_commit": image_source,
        "platform": "linux/amd64",
        "rootfs_path": str(rootfs),
    }
    binding_matches = all(pin.get(name) == value for name, value in immutable.items())

    revision = pin.get("revision")
    if type(revision) is not int or revision < 1:
        raise CapabilityUnavailableError("Existing workspace image revision is invalid")
    if binding_matches and pin.get("qualification_sha256") == qualification:
        return revision

    return ledger.pin_image(
        workspace,
        **arguments,
        expected_revision=revision,
    )


def _finalize(args: argparse.Namespace) -> int:
    if os.geteuid() == 0:
        raise CapabilityUnavailableError("Final core runtime ownership must be unprivileged")
    with _core_runtime_lock():
        return _finalize_owned(args)


def _finalize_owned(args: argparse.Namespace) -> int:
    from potbot.persistence.database import _identifier

    workspace, principal = UUID(args.workspace_id), UUID(args.principal_id)
    schema = _identifier(args.schema)
    home = Path(args.home).resolve(strict=True)
    private = Path(args.private).resolve(strict=True)
    rootfs = Path(args.rootfs).resolve(strict=True)
    qualification = args.qualification_sha256
    image_digest = args.image_digest
    image_source = args.image_source
    xpra = Path(args.xpra_binary)
    if (
        _HEX.fullmatch(qualification) is None
        or _HEX.fullmatch(image_digest) is None
        or _COMMIT.fullmatch(image_source) is None
        or _HEX.fullmatch(args.xpra_sha256) is None
        or not xpra.is_absolute()
    ):
        raise InvalidInputError("Image, qualification or Xpra identity is invalid")
    _ensure_directory(private / "xpra-logs", os.geteuid(), os.getegid(), 0o700)

    paths = {
        "home": home,
        "model_staging": Path(args.model_staging).resolve(strict=True),
        "shared_models": Path(args.shared_models).resolve(strict=True),
        "shared_tools": Path(args.shared_tools).resolve(strict=True),
        "ai_config_dir": Path(args.ai_config).resolve(strict=True),
        "ai_history_dir": Path(args.ai_past).resolve(strict=True),
        "controller_ledger": private / "leases.sqlite",
    }
    ledger = WorkspaceLeaseLedger(paths["controller_ledger"], workspace_home=home)
    if ledger.held_xpra_leases(workspace, principal):
        from potbot.tools.xpra_lease_recovery import recover_stopped_xpra_leases

        monitor = _monitor_environment()
        recovered = recover_stopped_xpra_leases(
            ledger,
            workspace,
            principal,
            worker_cgroups=Path(monitor["POTBOT_OPERATOR_CGROUP_ROOT"]),
            distro_was_stopped=args.cold_xpra_recovery,
        )
        for generation in recovered:
            print(
                f"[Potbot WSL] Reconciled stopped Xpra application lease {generation}",
                file=sys.stderr,
            )
    if args.cold_xpra_recovery:
        from potbot.context.placeholder_recovery import recover_stopped_context_placeholders

        monitor = _monitor_environment()
        recovered_placeholders = recover_stopped_context_placeholders(
            ledger,
            workspace,
            worker_cgroups=Path(monitor["POTBOT_OPERATOR_CGROUP_ROOT"]),
            distro_was_stopped=True,
        )
        for generation in recovered_placeholders:
            print(
                f"[Potbot WSL] Reconciled completed context placeholder lease {generation}",
                file=sys.stderr,
                flush=True,
            )
    try:
        _activate_workspace_image_pin(
            ledger,
            workspace,
            image_digest=image_digest,
            image_source=image_source,
            rootfs=rootfs,
            qualification=qualification,
        )
    except StateMismatchError:
        held = ledger.held_xpra_leases(workspace, principal)
        if held:
            raise StateMismatchError(
                f"Xpra application lease {held[0].lease.generation} is held; "
                "stop Potbot normally so Windows can verify the owned WSL distro has stopped, then start it again."
            ) from None
        raise

    entrypoints = {}
    variant = getattr(args, "image_variant", "system-v1")
    if variant in {"pixelcue-v1", "stemlab-metadata-v1"}:
        if variant == "pixelcue-v1":
            from potbot.tools.pixelcue_worker import EXECUTABLE
        else:
            from potbot.tools.stemlab_metadata_worker import EXECUTABLE

        executable = rootfs / Path(EXECUTABLE).relative_to("/")
        info = executable.lstat()
        if (
            executable.resolve(strict=True) != executable
            or not stat.S_ISREG(info.st_mode)
            or info.st_uid != 0
            or info.st_mode & 0o022
            or not info.st_mode & 0o111
            or not 0 < info.st_size <= 65536
        ):
            raise CapabilityUnavailableError("Selected image worker has unsafe executable pins")
        entrypoints[EXECUTABLE] = _sha(executable)
    manifest = private / "operator.json"
    _write_private(
        manifest,
        {
            "workspace_id": str(workspace),
            "image_digest": image_digest,
            "qualification_sha256": qualification,
            "rootfs": str(rootfs),
            **{name: str(value) for name, value in paths.items()},
            **({"tool_entrypoints": entrypoints} if entrypoints else {}),
        },
    )
    _write_private(
        private / "operator-context.json",
        {
            "profile": "potbot.operator-context/1",
            "workspace_id": str(workspace),
            "principal_id": str(principal),
            "schema": schema,
        },
    )
    from potbot.tools.managed_browser_egress import managed_browser_egress

    policy = private / "xpra-apps.json"
    _write_private(
        policy,
        {
            "workspaceId": str(workspace),
            "principalId": str(principal),
            "ledger": str(paths["controller_ledger"]),
            "runtime": {
                "imageDigest": image_digest,
                "qualificationSha256": qualification,
                "rootfs": str(rootfs),
                "home": str(home),
                "modelStaging": str(paths["model_staging"]),
                "sharedModels": str(paths["shared_models"]),
                "sharedTools": str(paths["shared_tools"]),
                "aiConfig": str(paths["ai_config_dir"]),
                "aiPast": str(paths["ai_history_dir"]),
            },
            "browserLeases": True,
            "strictXpraInput": True,
            **managed_browser_egress(workspace),
            "recipes": [
                {
                    "kind": "terminal",
                    "title": "Bash (xterm)",
                    "argv": ["/usr/bin/xterm", "-fa", "Monospace", "-e", "/bin/bash"],
                },
                {
                    "kind": "controlled-browser",
                    "title": "Controlled Chromium",
                    "argv": [
                        "/opt/potbot/browser/bin/python",
                        "/opt/potbot/browser_worker.py",
                        "--engine",
                        "playwright",
                    ],
                },
            ],
        },
    )
    state = private / "core-state.json"
    _write_private(
        state,
        {
            "workspaceId": str(workspace),
            "principalId": str(principal),
            "manifest": str(manifest),
            "policy": str(policy),
            "home": str(home),
            "private": str(private),
            "python": str(Path(sys.executable).resolve()),
            "imageDigest": image_digest,
            "imageSource": image_source,
            "imageVariant": variant,
            "qualificationSha256": qualification,
            "xpraBinary": str(xpra),
            "xpraSha256": args.xpra_sha256,
        },
    )
    print(json.dumps({"state": str(state)}, sort_keys=True))
    return 0


def _qualification_stage(name: str) -> None:
    print(f"[Potbot WSL] qualification: {name}", file=sys.stderr, flush=True)
    print(f"POTBOT_QUALIFICATION_STAGE={name}", file=sys.stderr, flush=True)


def _prepare(args: argparse.Namespace) -> int:
    _qualification_stage("runtime-preflight")
    if not sys.platform.startswith("linux") or os.geteuid() != 0 or not sys.flags.isolated:
        raise CapabilityUnavailableError(
            "Core runtime preparation requires isolated root Python in WSL"
        )
    if (
        _HEX.fullmatch(args.source_sha256) is None
        or _COMMIT.fullmatch(args.consumer_commit) is None
        or _COMMIT.fullmatch(args.image_source) is None
    ):
        raise InvalidInputError("Core source identity is invalid")
    source = _protected_root(Path(args.source_root))
    from potbot.persistence.database import _identifier

    schema = _identifier(args.schema)
    xpra, xpra_sha256 = _installed_xpra()
    _ensure_xpra_readonly_registration()
    _ensure_x11_socket_directory()

    _qualification_stage("service-identities")
    service, auditor = _ensure_user()
    _qualification_stage("legacy-service-migration")
    _retire_legacy_user_service(service)
    python = source / ".venv/bin/python"
    if not python.is_file():
        raise CapabilityUnavailableError("Core runtime virtual environment is missing")

    _qualification_stage("scoped-launcher")
    _ensure_scoped_launcher(source, python, service, auditor)

    _qualification_stage("sandbox-image")
    from potbot.sandbox_image_selection import installed_selection

    selection = installed_selection(UUID(args.workspace_id), args.image_source)
    rootfs, image = _verify_image(
        source,
        args.source_sha256,
        selection.source_commit,
        service,
        consumer_commit=args.consumer_commit,
        variant=selection.variant,
        expected_digest=selection.image_digest,
        cold_start=args.cold_xpra_recovery,
    )

    _qualification_stage("workspace-state")
    base = Path("/home") / service.pw_name / ".local/share/potbot/core" / args.workspace_id
    private = base / "private"
    home = base / "home"
    staging = base / "model-staging"
    models = selection.pixelcue_models_root or base / "models"
    if selection.pixelcue_models_root is not None:
        info = models.lstat()
        if (
            models.resolve(strict=True) != models
            or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != service.pw_uid
            or info.st_mode & 0o022
        ):
            raise CapabilityUnavailableError(
                "Selected PixelCue model root is redirected or writable by others"
            )
    tools = base / "tools"
    ai = base / "ai"
    past = base / "ai-past"
    for path, gid, mode in (
        (base, service.pw_gid, 0o700),
        (private, service.pw_gid, 0o700),
        (home, service.pw_gid, 0o700),
        (staging, service.pw_gid, 0o700),
        (models, service.pw_gid, 0o755),
        (tools, 69, 0o2775),
        (ai, service.pw_gid, 0o775),
        (past, service.pw_gid, 0o700),
    ):
        if path != selection.pixelcue_models_root:
            _ensure_directory(path, service.pw_uid, gid, mode)
    _ensure_directory(home / ".tmp", service.pw_uid, service.pw_gid, 0o700)

    _qualification_stage("finalize")
    # runuser does not start a logind session. Provision the ordinary systemd
    # user runtime directory before taking the same lock as the live core.
    runtime = Path(f"/run/user/{service.pw_uid}")
    if not runtime.is_dir():
        _run(
            ["/usr/bin/systemctl", "start", f"user-runtime-dir@{service.pw_uid}.service"],
            timeout=30,
        )
    command = [
        "/usr/sbin/runuser",
        "-u",
        service.pw_name,
        "--",
        str(python),
        "-I",
        "-B",
        "-m",
        "potbot.wsl_core_runtime",
        "finalize",
        "--workspace-id",
        args.workspace_id,
        "--principal-id",
        args.principal_id,
        "--schema",
        schema,
        "--rootfs",
        str(rootfs),
        "--image-digest",
        image["digest"],
        "--image-source",
        image["source"],
        "--qualification-sha256",
        image["qualification"],
        "--image-variant",
        selection.variant,
        "--xpra-binary",
        str(xpra),
        "--xpra-sha256",
        xpra_sha256,
        "--home",
        str(home),
        "--private",
        str(private),
        "--model-staging",
        str(staging),
        "--shared-models",
        str(models),
        "--shared-tools",
        str(tools),
        "--ai-config",
        str(ai),
        "--ai-past",
        str(past),
        *(["--cold-xpra-recovery"] if args.cold_xpra_recovery else []),
    ]
    result = subprocess.run(
        command,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode:
        for label, output in (("stdout", result.stdout), ("stderr", result.stderr)):
            if output:
                bounded = output[-16384:]
                print(
                    f"--- finalize {label} ---\n{bounded}",
                    file=sys.stderr,
                    flush=True,
                )
        raise CapabilityUnavailableError("Required WSL core-runtime finalize command failed")
    if result.stderr.strip():
        print(result.stderr[-16384:].rstrip(), file=sys.stderr, flush=True)
    _qualification_stage("complete")
    print(result.stdout.strip())
    return 0


def _monitor_environment() -> dict[str, str]:
    if not MONITOR_ENV.is_file() or MONITOR_ENV.is_symlink():
        raise CapabilityUnavailableError("Scoped worker monitor environment is missing")
    result: dict[str, str] = {}
    for line in MONITOR_ENV.read_text(encoding="ascii").splitlines():
        if line == "# Managed by Potbot scoped launcher v2; do not edit":
            continue
        if not line or "=" not in line:
            raise CapabilityUnavailableError("Scoped worker monitor environment is invalid")
        name, value = line.split("=", 1)
        if name not in _MONITOR_KEYS or name in result or not value:
            raise CapabilityUnavailableError("Scoped worker monitor environment is invalid")
        result[name] = value
    if set(result) != _MONITOR_KEYS:
        raise CapabilityUnavailableError("Scoped worker monitor environment is incomplete")
    return result


def _core_child_environment(token: str) -> dict[str, str]:
    import pwd

    from potbot.syn_release.windows_custody import CUSTODY_ENVIRONMENT, REQUIRED_MARKER

    account = pwd.getpwuid(os.geteuid())
    runtime = f"/run/user/{os.geteuid()}"
    env = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": account.pw_dir,
        "LANG": "C.UTF-8",
        "PYTHONNOUSERSITE": "1",
        "XDG_RUNTIME_DIR": runtime,
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + runtime + "/bus",
        "POTBOT_XPRA_BRIDGE_TOKEN": token,
        "POTBOT_NON_INTERACTIVE": "1",
    }
    if os.environ.get("POTBOT_DSN"):
        env["POTBOT_DSN"] = os.environ["POTBOT_DSN"]
    for name in (*CUSTODY_ENVIRONMENT, REQUIRED_MARKER):
        value = os.environ.get(name)
        if not value:
            raise CapabilityUnavailableError("Parent keystore capability was not inherited")
        env[name] = value
    env.update(_monitor_environment())
    return env


class _CoreStopped(Exception):
    """The Windows owner disappeared or requested shutdown during startup."""


def _check_core_stop(stopped: threading.Event) -> None:
    if stopped.is_set():
        raise _CoreStopped


@contextmanager
def _core_runtime_lock(path: Path | None = None) -> Iterator[None]:
    """One core runtime per Linux user, including across workspace/source copies."""
    import fcntl

    path = path or Path(f"/run/user/{os.geteuid()}/potbot-core-runtime.lock")
    directory = path.parent
    info = directory.stat()
    if (
        directory.resolve(strict=True) != directory
        or not directory.is_dir()
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) & 0o077
    ):
        raise InvalidInputError("Core runtime lock directory is not private")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise InvalidInputError("Core runtime lock file is not private")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CapabilityUnavailableError(
                "A Potbot WSL core runtime is already running or stopping"
            ) from None
        # Keep the inode: unlinking a lock lets a new process lock a different
        # inode while this generation is still cleaning up.
        yield
    finally:
        os.close(fd)


def _watch_parent_lifetime(stopped: threading.Event, fd: int = 0) -> None:
    """EOF on the owner-only control pipe requests cleanup; no payload is accepted."""
    import select

    try:
        while not stopped.is_set():
            ready, _, _ = select.select([fd], [], [], 0.5)
            if ready:
                os.read(fd, 1)
                stopped.set()
                return
    except (OSError, ValueError):
        stopped.set()


def _secret_service_command(source: Path) -> list[str]:
    # The system interpreter supplies Ubuntu's dbus-next. It has no Potbot
    # installation, and -I deliberately ignores cwd, user site and PYTHONPATH.
    # Import only the src directory from the already protected staged tree.
    import_root = source / "src"
    module = import_root / "potbot" / "syn_release" / "secret_service_proxy.py"
    try:
        valid = (
            source == source.resolve(strict=True)
            and import_root == import_root.resolve(strict=True)
            and import_root.is_dir()
            and module == module.resolve(strict=True)
            and module.is_file()
        )
    except OSError:
        valid = False
    if not valid:
        raise CapabilityUnavailableError(
            "Staged Secret Service source package is missing or invalid"
        )
    code = (
        "import sys;"
        "sys.path.insert(0,sys.argv[1]);"
        "from potbot.syn_release.secret_service_proxy import main;"
        "raise SystemExit(main())"
    )
    return ["/usr/bin/python3.12", "-I", "-B", "-c", code, str(import_root)]


def _start_secret_service(
    source: Path, env: dict[str, str], stopped: threading.Event
) -> subprocess.Popen[bytes]:
    process = subprocess.Popen(
        _secret_service_command(source),
        env=env,
        stdin=subprocess.DEVNULL,
    )
    try:
        # Cold imports on a busy Windows volume can outlast the old 50 polls.
        # Keep the same child alive and still honour cancellation between probes.
        deadline = time.monotonic() + 90
        probe_timeouts = 0
        while time.monotonic() < deadline:
            _check_core_stop(stopped)
            if process.poll() is not None:
                raise CapabilityUnavailableError(
                    "Parent-backed Secret Service exited during startup"
                )
            try:
                probe = subprocess.run(
                    ["/usr/bin/busctl", "--user", "--quiet", "status", "org.freedesktop.secrets"],
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                probe_timeouts += 1
                if probe_timeouts >= 3:
                    raise
                stopped.wait(0.5)
                continue
            probe_timeouts = 0
            if probe.returncode == 0:
                return process
            stopped.wait(min(0.5, max(0.0, deadline - time.monotonic())))
        raise CapabilityUnavailableError("Parent-backed Secret Service did not become ready")
    except BaseException:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        raise


def _core_stage(stage: str) -> None:
    print("POTBOT_CORE_STAGE=" + stage, flush=True)


def _await_operator(
    operator: subprocess.Popen[Any], attachment: Any, stopped: threading.Event
) -> None:
    """Allow cold imports and history recovery before the first attestation."""
    deadline = time.monotonic() + 120
    while True:
        _check_core_stop(stopped)
        if operator.poll() is not None:
            raise CapabilityUnavailableError("Managed WSL operator exited during startup")
        try:
            attachment.require_healthy()
            return
        except CapabilityUnavailableError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            stopped.wait(min(0.25, remaining))


def _await_xpra(
    process: subprocess.Popen[Any], workspace: UUID, token: str, stopped: threading.Event
) -> None:
    """Require an authenticated bridge response, not merely an open port."""
    # The bridge prepares the checked display before binding its HTTP port.
    deadline = time.monotonic() + XPRA_STARTUP_TIMEOUT + 30
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(
        "http://127.0.0.1:8766/v1/xpra/status",
        headers={"Authorization": "Bearer " + token},
    )
    while time.monotonic() < deadline:
        _check_core_stop(stopped)
        if process.poll() is not None:
            raise CapabilityUnavailableError("Managed WSL Xpra bridge exited during startup")
        try:
            with opener.open(request, timeout=1) as response:
                raw = response.read(8193)
                document = json.loads(raw) if len(raw) <= 8192 else None
                if (
                    isinstance(document, dict)
                    and document.get("workspaceId") == str(workspace)
                    and document.get("available") is True
                ):
                    return
        except (OSError, ValueError):
            pass
        stopped.wait(0.25)
    raise CapabilityUnavailableError("Managed WSL Xpra bridge readiness timed out")


def _run_core(args: argparse.Namespace) -> int:
    if os.geteuid() == 0:
        raise CapabilityUnavailableError("Core operator/Xpra runtime must be unprivileged")
    with _core_runtime_lock():
        stopped = threading.Event()
        previous = {}

        def halt(_signum: int, _frame: object) -> None:
            stopped.set()

        for name in ("SIGTERM", "SIGINT", "SIGHUP"):
            signum = getattr(signal, name)
            previous[signum] = signal.signal(signum, halt)
        watcher = None
        if args.parent_stdin:
            watcher = threading.Thread(target=_watch_parent_lifetime, args=(stopped,), daemon=True)
            watcher.start()
        try:
            return _run_core_owned(args, stopped)
        except _CoreStopped:
            return 0
        finally:
            stopped.set()
            if watcher is not None:
                watcher.join(timeout=1)
            for signum, handler in previous.items():
                signal.signal(signum, handler)


def _run_core_owned(args: argparse.Namespace, stopped: threading.Event) -> int:
    _check_core_stop(stopped)
    state = Path(args.state)
    if (
        not state.is_absolute()
        or state.is_symlink()
        or not state.is_file()
        or state.resolve(strict=True) != state
        or state.stat().st_uid != os.geteuid()
        or stat.S_IMODE(state.stat().st_mode) & 0o077
    ):
        raise InvalidInputError("Core runtime state is not private")
    data = json.loads(state.read_text(encoding="utf-8"))
    workspace = UUID(data["workspaceId"])
    UUID(data["principalId"])  # Validate retained scope even though the operator owns it.
    manifest, policy, home, private = (
        Path(data[key]).resolve(strict=True) for key in ("manifest", "policy", "home", "private")
    )
    python = Path(data["python"]).resolve(strict=True)
    token = os.environ.get("POTBOT_XPRA_BRIDGE_TOKEN", "")
    if not 32 <= len(token) <= 4096 or "\n" in token or "\r" in token:
        raise CapabilityUnavailableError("Xpra bridge token was not inherited")

    from potbot.tools.operator_attachment_s13 import OperatorAttachmentClient, mount_fingerprint
    from potbot.tools.operator_cli import parse_manifest

    paths = parse_manifest(manifest)
    socket_path = private / "operator.sock"
    attachment = OperatorAttachmentClient(
        socket_path=socket_path,
        workspace_id=paths.workspace_id,
        image_digest=paths.image_digest,
        qualification_sha256=paths.qualification_sha256,
        mounts_sha256=mount_fingerprint(paths.ai_config_dir, paths.ai_history_dir),
    )
    source = python.parents[2].resolve(strict=True)
    _protected_root(source)
    env = _core_child_environment(token)
    env.update(
        {
            "POTBOT_OPERATOR_REQUIRED": "1",
            "POTBOT_OPERATOR_CONTEXT_CONFIG": str(private / "operator-context.json"),
            "POTBOT_OPERATOR_SOCKET": str(socket_path),
            "POTBOT_OPERATOR_WORKSPACE_ID": str(workspace),
            "POTBOT_OPERATOR_IMAGE_DIGEST": paths.image_digest,
            "POTBOT_OPERATOR_QUALIFICATION_SHA256": paths.qualification_sha256,
            "POTBOT_OPERATOR_MOUNTS_SHA256": attachment.mounts_sha256,
            "POTBOT_OPERATOR_SCOPED_LAUNCHER": str(SCOPED_SOCKET),
            "POTBOT_GUI_AUDIT_REQUIRED": "1",
            "POTBOT_MANAGED_WSL_XPRA": "1",
            "POTBOT_XPRA_LOG_ROOT": str(private / "xpra-logs"),
            "POTBOT_XPRA_SHA256": data["xpraSha256"],
            "POTBOT_XPRA_BRIDGE_TOKEN": token,
        }
    )
    _core_stage("secret-service")
    _check_core_stop(stopped)
    secret_service = _start_secret_service(source, env, stopped)
    operator = None
    try:
        _check_core_stop(stopped)
        _core_stage("operator-starting")
        operator = subprocess.Popen(
            [
                str(python),
                "-I",
                "-B",
                "-m",
                "potbot.startup",
                "operator",
                "run",
                "--manifest",
                str(manifest),
                "--socket-path",
                str(socket_path),
            ],
            env=env,
            stdin=subprocess.DEVNULL,
        )
        _core_stage("operator-health")
        _await_operator(operator, attachment, stopped)
        _check_core_stop(stopped)
        if data.get("imageVariant", "system-v1") == "system-v1":
            try:
                from potbot.tools.managed_agent_displays import (
                    managed_agent_context,
                    managed_agent_display_spec,
                )

                _, _, workspace_name = managed_agent_context(paths, UUID(data["principalId"]), env)
                current_policy = json.loads(policy.read_text(encoding="utf-8"))
                current_policy["agentDisplays"] = managed_agent_display_spec(
                    private, workspace_name
                )
                _write_private(policy, current_policy)
                print("[Potbot WSL] Private agent Xpra displays admitted", flush=True)
            except Exception:
                # Ordinary operator Xpra must survive a missing agent capability;
                # do not expose a private display or claim its readiness.
                print(
                    "[Potbot WSL] Private agent Xpra display admission unavailable",
                    file=sys.stderr,
                    flush=True,
                )
        # Only the exact managed workspace path is accepted from the trusted
        # Windows parent. No socket/approval key is passed into guest apps.
        from potbot.tools.managed_native_owner_broker import socket_path

        broker_socket = os.environ.get("POTBOT_NATIVE_OWNER_SOCKET")
        current_policy = json.loads(policy.read_text(encoding="utf8"))
        current_policy.pop("nativeOwnerOperator", None)
        if broker_socket is not None:
            if broker_socket != socket_path(workspace):
                raise ScopeDeniedError("Native owner broker socket differs from workspace")
            current_policy["nativeOwnerOperator"] = {"socket": broker_socket}
        _write_private(policy, current_policy)
        _core_stage("xpra-starting")
        xpra_env = dict(env)
        approval_key = os.environ.get("POTBOT_XPRA_APPROVAL_KEY")
        if approval_key:
            xpra_env["POTBOT_XPRA_APPROVAL_KEY"] = approval_key
        xpra = subprocess.Popen(
            [
                str(python),
                "-I",
                "-B",
                "-m",
                "potbot.tools.x11_workspace_server",
                "--workspace-id",
                str(workspace),
                "--sandbox-root",
                str(home),
                *(part for origin in UI_BROWSER_ORIGINS for part in ("--browser-origin", origin)),
                "--port",
                "8766",
                "--apps-policy",
                str(policy),
                "--xpra-binary",
                data["xpraBinary"],
            ],
            env=xpra_env,
            stdin=subprocess.DEVNULL,
        )
        _await_xpra(xpra, workspace, token, stopped)
        _core_stage("xpra-wsl-ready")
        while not stopped.wait(0.5):
            if operator.poll() is not None:
                raise CapabilityUnavailableError("Managed WSL operator stopped")
            if secret_service.poll() is not None:
                raise CapabilityUnavailableError("Parent-backed Secret Service stopped")
            if xpra.poll() is not None:
                raise CapabilityUnavailableError("Managed WSL Xpra bridge stopped")
        return 0
    finally:
        # Xpra settles GUI leases while the operator and its credentials are live.
        deadline = time.monotonic() + 15
        for process in (locals().get("xpra"), operator, secret_service):
            if process is None:
                continue
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    prepare = commands.add_parser("prepare")
    prepare.add_argument("--workspace-id", required=True)
    prepare.add_argument("--principal-id", required=True)
    prepare.add_argument("--schema", default="potbot")
    prepare.add_argument("--source-root", required=True)
    prepare.add_argument("--source-sha256", required=True)
    prepare.add_argument("--consumer-commit", required=True)
    prepare.add_argument("--image-source", required=True)
    prepare.add_argument("--cold-xpra-recovery", action="store_true", help=argparse.SUPPRESS)

    finalize = commands.add_parser("finalize")
    finalize.add_argument("--workspace-id", required=True)
    finalize.add_argument("--principal-id", required=True)
    finalize.add_argument("--schema", default="potbot")
    finalize.add_argument("--rootfs", required=True)
    finalize.add_argument("--image-digest", required=True)
    finalize.add_argument("--image-source", required=True)
    finalize.add_argument(
        "--image-variant",
        choices=("system-v1", "pixelcue-v1", "stemlab-metadata-v1"),
        default="system-v1",
    )
    finalize.add_argument("--qualification-sha256", required=True)
    finalize.add_argument("--xpra-binary", required=True)
    finalize.add_argument("--xpra-sha256", required=True)
    finalize.add_argument("--home", required=True)
    finalize.add_argument("--private", required=True)
    finalize.add_argument("--model-staging", required=True)
    finalize.add_argument("--shared-models", required=True)
    finalize.add_argument("--shared-tools", required=True)
    finalize.add_argument("--ai-config", required=True)
    finalize.add_argument("--ai-past", required=True)
    finalize.add_argument("--cold-xpra-recovery", action="store_true", help=argparse.SUPPRESS)

    run = commands.add_parser("run")
    run.add_argument("--state", required=True)
    run.add_argument("--parent-stdin", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.action == "prepare":
            return _prepare(args)
        if args.action == "finalize":
            return _finalize(args)
        return _run_core(args)
    except (
        ScopeDeniedError,
        StateMismatchError,
        CapabilityUnavailableError,
        InvalidInputError,
        OSError,
        ValueError,
        KeyError,
        subprocess.TimeoutExpired,
    ) as error:
        if args.action == "run":
            _core_stage("runtime-failed")
        print(
            "Managed WSL operation timed out"
            if isinstance(error, subprocess.TimeoutExpired)
            else str(error),
            file=sys.stderr,
            flush=True,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
