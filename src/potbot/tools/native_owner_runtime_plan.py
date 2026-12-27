"""Exact signed-image launch plan for an uninstrumented native owner browser.

This is a distinct host-side recipe: no workspace/agent home, shared tool or
model mount, no legacy browser control socket and no trace/debug adapter.
A trusted metadata-only cgroup broker must validate the plan and enforce its
resident/swap ceilings before dispatch. No production broker is registered.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID

from potbot.domain.errors import CapabilityUnavailableError, ScopeDeniedError
from potbot.tools.isolation import IsolationLaunch, _seccomp_fd
from potbot.tools.shared_workspace_isolation import SharedWorkspaceRuntime
from potbot.tools.workspace_concurrency import WorkspaceLeaseLedger
from potbot.tools.workspace_supervision import validate_runtime_pin

NATIVE_OWNER_COMMAND = (
    "/opt/potbot/browser/bin/python",
    "/opt/potbot/native_owner_browser_worker.py",
)
PHYSICAL_BYTES = 2 * 1024**3
VIRTUAL_BYTES = 96 * 1024**3
_SHA = re.compile(r"[0-9a-f]{64}\Z")


def _path(value: PurePosixPath) -> str:
    if not value.is_absolute() or ".." in value.parts or "\x00" in str(value):
        raise ScopeDeniedError("Invalid native owner launch path")
    return str(value)


def native_owner_argv(
    rootfs: PurePosixPath,
    display: int,
    authority: PurePosixPath,
    gateway: PurePosixPath,
    seccomp_fd: int,
    status_fd: int,
) -> tuple[str, ...]:
    """Single recipe. Supplied paths must already be admitted by the host."""
    if (
        type(display) is not int
        or not 100 <= display <= 999
        or type(seccomp_fd) is not int
        or type(status_fd) is not int
        or min(seccomp_fd, status_fd) < 3
        or seccomp_fd == status_fd
    ):
        raise ScopeDeniedError("Invalid native owner launch descriptors or display")
    return (
        "/usr/bin/prlimit",
        f"--as={VIRTUAL_BYTES}",
        "--cpu=600",
        "--fsize=134217728",
        "--nofile=512",
        "--",
        "/usr/bin/bwrap",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--uid",
        "1000",
        "--gid",
        "1000",
        "--ro-bind",
        _path(rootfs),
        "/",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/home",
        "--dir",
        "/home/.tmp",
        "--dir",
        "/home/.tmp/.X11-unix",
        "--ro-bind",
        f"/tmp/.X11-unix/X{display}",
        f"/home/.tmp/.X11-unix/X{display}",
        "--ro-bind",
        _path(authority),
        "/home/.tmp/potbot-agent-Xauthority",
        "--dir",
        "/home/.tmp/.potbot-connect",
        "--ro-bind",
        _path(gateway),
        "/home/.tmp/.potbot-connect/egress.sock",
        "--clearenv",
        "--setenv",
        "DISPLAY",
        f":{display}",
        "--setenv",
        "XAUTHORITY",
        "/home/.tmp/potbot-agent-Xauthority",
        "--setenv",
        "HOME",
        "/home/.tmp",
        "--setenv",
        "PATH",
        "/usr/bin:/bin",
        "--setenv",
        "LANG",
        "C.UTF-8",
        "--chdir",
        "/home/.tmp",
        "--seccomp",
        str(seccomp_fd),
        "--json-status-fd",
        str(status_fd),
        "--",
        *NATIVE_OWNER_COMMAND,
    )


def recipe_sha256() -> str:
    """Fingerprint the recipe, private seccomp variant and physical limits."""
    value = {
        "hostFilterSourceSha256": hashlib.sha256(
            Path(__file__).with_name("isolation.py").read_text(encoding="utf8").encode()
        ).hexdigest(),
        "argv": native_owner_argv(
            PurePosixPath("/fixture/rootfs"),
            321,
            PurePosixPath("/fixture/display/auth"),
            PurePosixPath("/fixture/gateway/connect.sock"),
            3,
            4,
        ),
        "hostBrokerSourceSha256": {
            name: hashlib.sha256(
                Path(__file__).with_name(name).read_text(encoding="utf8").encode()
            ).hexdigest()
            for name in (
                "native_owner_cgroup.py",
                "native_owner_display.py",
                "native_owner_factory.py",
                "native_owner_approvals.py",
                "native_owner_process.py",
                "native_owner_lifecycle.py",
                "native_owner_viewer.py",
                "native_owner_viewer_routes.py",
                "native_owner_operator_channel.py",
                "native_owner_broker_service.py",
                "browser_approval_proof.py",
                "native_owner_runtime_plan.py",
            )
        },
        "seccomp": "private_owner_browser_ipc+private_owner_chromium_nested",
        "residentBytes": PHYSICAL_BYTES,
        "swapBytes": 0,
        "monitor": "metadata-only-cgroup-v1",
    }
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def validate_native_owner_evidence(
    raw: bytes,
    *,
    expected_sha256: str,
    image_digest: str,
    worker_sha256: str,
    join_sha256: str,
    xpra_sha256: str,
) -> None:
    """Only a host-pinned, exact-image qualification can admit this recipe.

    A window/startup receipt or an overlay test of an older image is insufficient.
    The expected hash must come from trusted operator configuration, not the
    approval payload or a qualification claimant. There is no default evidence.
    """
    if (
        type(raw) is not bytes
        or not 1 <= len(raw) <= 16384
        or not all(
            isinstance(d, str) and _SHA.fullmatch(d)
            for d in (expected_sha256, image_digest, worker_sha256, join_sha256, xpra_sha256)
        )
        or hashlib.sha256(raw).hexdigest() != expected_sha256
    ):
        raise CapabilityUnavailableError("Native owner qualification evidence unavailable")

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        if len({k for k, _ in pairs}) != len(pairs):
            raise ValueError()
        return dict(pairs)

    try:
        data = json.loads(raw, object_pairs_hook=unique)
        expected = {
            "schema": "potbot.native-owner-runtime-qualification/v3",
            "imageDigest": image_digest,
            "workerSha256": worker_sha256,
            "joinSha256": join_sha256,
            "xpraSha256": xpra_sha256,
            "recipeSha256": recipe_sha256(),
            "signedImageVerified": True,
            "unmodifiedRootfs": True,
            "nativeRendererSandboxVerified": True,
            "exclusiveOwnerDisplayVerified": True,
            "authenticatedOwnerViewerVerified": True,
            "separateDisplayBrowserGroupsVerified": True,
            "metadataOnlyCgroupVerified": True,
            "opaqueTlsVerified": True,
            "noBrowserInstrumentation": True,
            "retirementVerified": True,
            "externalRequests": 0,
        }
        if (
            type(data) is not dict
            or set(data) != set(expected)
            or any(type(data[k]) is not type(v) or data[k] != v for k, v in expected.items())
        ):
            raise ValueError()
    except (ValueError, TypeError, UnicodeError):
        raise CapabilityUnavailableError(
            "Native owner qualification is incomplete or mismatched"
        ) from None


def _private_file(path: Path, *, socket: bool = False) -> os.stat_result:
    info = path.lstat()
    if (
        path.resolve(strict=True) != path
        or path.is_symlink()
        or info.st_uid != os.geteuid()
        or (not stat.S_ISSOCK(info.st_mode) if socket else not stat.S_ISREG(info.st_mode))
        or stat.S_IMODE(info.st_mode) != 0o600
        or (not socket and info.st_nlink != 1)
    ):
        raise ScopeDeniedError("Native owner private capability ownership changed")
    return info


def _private_directory(path: Path) -> None:
    info = path.lstat()
    if (
        path.resolve(strict=True) != path
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ScopeDeniedError("Native owner capability directory is not private")


def require_native_owner_qualification(
    *,
    ledger: WorkspaceLeaseLedger,
    runtime: SharedWorkspaceRuntime,
    workspace_id: UUID,
    qualification: Path,
    qualification_sha256: str,
    join_sha256: str,
    xpra_sha256: str,
) -> Path:
    """Validate the immutable host-pinned evidence before any reservation."""
    validate_runtime_pin(ledger, runtime, workspace_id)
    rootfs = runtime.rootfs.resolve(strict=True)
    if rootfs == Path("/") or not rootfs.is_dir() or not (rootfs / "usr/bin/chromium").is_file():
        raise CapabilityUnavailableError("Signed native Chromium image unavailable")
    for guest in NATIVE_OWNER_COMMAND:
        asset = rootfs / guest.lstrip("/")
        if not asset.is_file() or not asset.resolve(strict=True).is_relative_to(rootfs):
            raise CapabilityUnavailableError("Signed native owner worker unavailable")
    worker = rootfs / NATIVE_OWNER_COMMAND[1].lstrip("/")
    with worker.open("rb") as file:
        worker_sha = hashlib.file_digest(file, "sha256").hexdigest()
    _private_directory(qualification.parent)
    _private_file(qualification)
    with os.fdopen(os.open(qualification, os.O_RDONLY | os.O_NOFOLLOW), "rb") as file:
        raw = file.read(16385)
    validate_native_owner_evidence(
        raw,
        expected_sha256=qualification_sha256,
        image_digest=runtime.image_digest,
        worker_sha256=worker_sha,
        join_sha256=join_sha256,
        xpra_sha256=xpra_sha256,
    )
    return rootfs


def prepare_native_owner_launch(
    *,
    ledger: WorkspaceLeaseLedger,
    runtime: SharedWorkspaceRuntime,
    workspace_id: UUID,
    session_id: UUID,
    qualification: Path,
    qualification_sha256: str,
    join_sha256: str,
    xpra_sha256: str,
    display: int,
    display_root: Path,
    authority: Path,
    gateway: Path,
    status_fd: int,
) -> IsolationLaunch:
    """Host-only. Prepare the exact command and filter FD; do not dispatch.

    The caller must own the dedicated display reservation and metadata-only
    cgroup broker; this function does not accept a caller-chosen executable,
    extra mounts, or an agent home. The broker must revalidate the immutable
    launch identity and apply the physical-memory/zero-swap ceiling.
    """
    if (
        platform.system() != "Linux"
        or platform.machine() not in {"x86_64", "aarch64"}
        or type(session_id) is not UUID
        or type(workspace_id) is not UUID
        or not all(os.access(path, os.X_OK) for path in ("/usr/bin/prlimit", "/usr/bin/bwrap"))
    ):
        raise CapabilityUnavailableError("Native owner runtime requires qualified Linux")
    rootfs = require_native_owner_qualification(
        ledger=ledger,
        runtime=runtime,
        workspace_id=workspace_id,
        qualification=qualification,
        qualification_sha256=qualification_sha256,
        join_sha256=join_sha256,
        xpra_sha256=xpra_sha256,
    )
    guest_roots = tuple(
        p.resolve(strict=True)
        for p in (
            runtime.rootfs,
            runtime.home,
            runtime.model_staging,
            runtime.shared_models,
            runtime.shared_tools,
            runtime.ai_config_dir,
            runtime.ai_history_dir,
            runtime.shared_skills,
        )
        if p is not None
    )
    if (
        type(display) is not int
        or not 100 <= display <= 999
        or authority.parent != display_root
        or authority.name != "Xauthority"
        or gateway.name != "connect.sock"
        or display_root == gateway.parent
        or any(
            p.is_relative_to(x) or x.is_relative_to(p)
            for p in (display_root, gateway.parent, qualification.parent)
            for x in guest_roots
        )
    ):
        raise ScopeDeniedError(
            "Native owner display and gateway must be separate from guest storage"
        )
    _private_directory(display_root)
    _private_directory(gateway.parent)
    _private_file(authority)
    _private_file(gateway, socket=True)
    x_socket = Path(f"/tmp/.X11-unix/X{display}")
    meta = x_socket.lstat()
    if x_socket.is_symlink() or not stat.S_ISSOCK(meta.st_mode) or meta.st_uid != os.geteuid():
        raise ScopeDeniedError("Native owner X11 socket is not operator-owned")
    os.fstat(status_fd)
    fd = _seccomp_fd(private_owner_browser_ipc=True, private_owner_chromium_nested=True)
    try:
        argv = native_owner_argv(
            PurePosixPath(rootfs),
            display,
            PurePosixPath(authority),
            PurePosixPath(gateway),
            fd,
            status_fd,
        )
        identity = hashlib.sha256(
            json.dumps(
                {
                    "schema": "native-owner-isolation/v1",
                    "workspace": str(workspace_id),
                    "session": session_id.hex,
                    "image": runtime.image_digest,
                    "nativeQualification": qualification_sha256,
                    "join": join_sha256,
                    "xpra": xpra_sha256,
                    "recipe": recipe_sha256(),
                    "display": display,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        return IsolationLaunch(argv, (fd, status_fd), identity)
    except BaseException:
        os.close(fd)
        raise
