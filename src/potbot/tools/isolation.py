"""Fail-closed Linux bubblewrap and seccomp launch construction.

Only the candidate is writable. System runtimes and explicitly selected assets
are read-only, the root is private, PID/network/user namespaces are private,
network and namespace/ptrace escape syscalls are denied, and capabilities are
dropped. Resource limits are per-process; the wall deadline covers the entire
namespace. Windows/macOS need a separately qualified backend.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import hashlib
import os
import platform
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError
from potbot.domain.serialization import content_hash
from potbot.tools.sandbox_environment import guest_defaults, valid_environment_options

_DENIED_SYSCALLS = (
    "socket",
    "socketpair",
    "connect",
    "bind",
    "listen",
    "accept",
    "accept4",
    "sendto",
    "sendmsg",
    "sendmmsg",
    "io_uring_setup",
    "io_uring_enter",
    "io_uring_register",
    "ptrace",
    "process_vm_readv",
    "process_vm_writev",
    "mount",
    "umount2",
    "pivot_root",
    "setns",
    "unshare",
    "bpf",
    "keyctl",
    "add_key",
    "request_key",
    "open_by_handle_at",
    "name_to_handle_at",
    "fsopen",
    "fsconfig",
    "fsmount",
    "move_mount",
    "open_tree",
    "mount_setattr",
    "pidfd_getfd",
    "perf_event_open",
    "userfaultfd",
)
_NAMESPACE_CLONE_FLAGS = (
    0x00020000,
    0x02000000,
    0x04000000,
    0x08000000,
    0x10000000,
    0x20000000,
    0x40000000,
)

_PRIVATE_IPC_SYSCALLS = frozenset(
    {
        "socket",
        "socketpair",
        "connect",
        "bind",
        "listen",
        "accept",
        "accept4",
        "sendto",
        "sendmsg",
        "sendmmsg",
    }
)


class _ArgumentComparison(ctypes.Structure):
    _fields_ = [
        ("arg", ctypes.c_uint),
        ("op", ctypes.c_uint),
        ("datum_a", ctypes.c_uint64),
        ("datum_b", ctypes.c_uint64),
    ]


def runtime_roots() -> tuple[Path, ...]:
    """An explicit system-runtime allowlist, never the parent of a repository."""
    roots: list[Path] = []
    for value in ("/usr", "/bin", "/lib", "/lib64", sys.base_prefix, sys.prefix):
        path = Path(value).absolute()
        if path.exists() and path not in roots:
            roots.append(path)
    return tuple(roots)


def _seccomp_fd(
    *,
    private_loopback_ipc: bool = False,
    private_x11_unix: bool = False,
    private_browser_unix: bool = False,
    private_syn_unix: bool = False,
    private_model_ipc: bool = False,
    private_owner_browser_ipc: bool = False,
    private_owner_chromium_nested: bool = False,
) -> int:
    """Default deny with optional explicit, namespace-confined X11 AF_UNIX IPC.

    X11 admission must also mount only the workspace socket into a private
    Bubblewrap filesystem, unshare the network and verify its Xauthority.
    Browser listening is limited to the separate exact-recipe profile with all
    writable paths confined to private tmpfs mounts; no additional socket domains.
    This syscall gate alone is not an X11 capability. Inference IPC requires
    its own private network namespace and a filesystem without host sockets;
    Unix/TCP streams and namespace-local route-query netlink are admitted by
    that explicit profile. No network capabilities or external routes are granted.
    The standalone owner browser has a distinct opt-in profile intended only
    for an independently qualified private namespace and opaque CONNECT proxy.
    The separate nested Chromium variant additionally permits only the
    browser's own nested user/PID/net namespaces; it cannot join another
    namespace, mount filesystems or alter any existing profile.
    """
    if (
        sum(
            (
                private_loopback_ipc,
                private_x11_unix,
                private_browser_unix,
                private_syn_unix,
                private_model_ipc,
                private_owner_browser_ipc,
            )
        )
        > 1
    ):
        raise CapabilityUnavailableError("IPC profiles must not be combined")
    if private_owner_chromium_nested and not private_owner_browser_ipc:
        raise CapabilityUnavailableError("Nested Chromium requires its distinct owner IPC profile")
    library = ctypes.util.find_library("seccomp")
    if library is None or not hasattr(os, "memfd_create"):
        raise CapabilityUnavailableError("libseccomp and Linux memfd support are required")
    lib = ctypes.CDLL(library, use_errno=True)
    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_syscall_resolve_name.restype = ctypes.c_int
    lib.seccomp_rule_add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint]
    lib.seccomp_rule_add.restype = ctypes.c_int
    lib.seccomp_rule_add_array.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.POINTER(_ArgumentComparison),
    ]
    lib.seccomp_rule_add_array.restype = ctypes.c_int
    lib.seccomp_export_bpf.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lib.seccomp_export_bpf.restype = ctypes.c_int
    context = lib.seccomp_init(0x7FFF0000)  # SCMP_ACT_ALLOW; unknown architectures are killed.
    if not context:
        raise CapabilityUnavailableError("seccomp policy could not be created")
    fd = -1
    try:
        for name in _DENIED_SYSCALLS:
            if private_owner_chromium_nested and name == "unshare":
                # Chromium's namespace availability probe and its renderer
                # capability drop use exactly unshare(CLONE_NEWUSER).
                # Any other unary argument remains denied below.
                continue
            if private_model_ipc and name in _PRIVATE_IPC_SYSCALLS:
                continue
            if private_owner_browser_ipc and name in _PRIVATE_IPC_SYSCALLS:
                continue
            if private_syn_unix and name in _PRIVATE_IPC_SYSCALLS:
                continue
            if private_loopback_ipc and name in _PRIVATE_IPC_SYSCALLS:
                continue
            # Only an exact browser recipe with private writable mounts may
            # accept local clients (Chromium's ProcessSingleton socket).
            if private_browser_unix and name in {
                "socket",
                "socketpair",
                "connect",
                "sendto",
                "sendmsg",
                "bind",
                "listen",
                "accept",
                "accept4",
            }:
                continue
            if private_x11_unix and name in {
                "socket",
                "socketpair",
                "connect",
                "sendto",
                "sendmsg",
            }:
                continue
            number = lib.seccomp_syscall_resolve_name(name.encode())
            if number >= 0 and lib.seccomp_rule_add(context, 0x00050001, number, 0) != 0:
                raise CapabilityUnavailableError("seccomp policy could not be compiled")
        if private_x11_unix or private_browser_unix or private_syn_unix:
            # Only AF_UNIX sockets. Bwrap's --unshare-all provides a separate
            # network namespace; filesystem paths visible to the guest are
            # limited to its verified rootfs, /home and the single Xpra socket.
            for syscall in (b"socket", b"socketpair"):
                number = lib.seccomp_syscall_resolve_name(syscall)
                if number < 0:
                    raise CapabilityUnavailableError("X11 AF_UNIX syscall unavailable")
                # Context default is ALLOW: block every domain OTHER than AF_UNIX.
                # SCMP_CMP_NE = 1. Using EQ here would accidentally reject
                # the one Unix-socket capability we are trying to grant.
                domain = _ArgumentComparison(0, 1, 1, 0)  # SCMP_CMP_NE AF_UNIX
                if (
                    lib.seccomp_rule_add_array(context, 0x00050001, number, 1, ctypes.byref(domain))
                    != 0
                ):
                    raise CapabilityUnavailableError("X11 AF_UNIX syscall policy failed")
        if private_loopback_ipc:
            # Linux AF_INET/AF_INET6 stream sockets inside --unshare-net only.
            # AF_UNIX pathname sockets remain forbidden: a shared pathname
            # socket is not isolated merely by a network namespace.
            socket_number = lib.seccomp_syscall_resolve_name(b"socket")
            pair_number = lib.seccomp_syscall_resolve_name(b"socketpair")
            if socket_number < 0 or pair_number < 0:
                raise CapabilityUnavailableError("debugger IPC syscall policy unavailable")
            socket_rules = [
                _ArgumentComparison(0, 2, 2, 0),  # domain < AF_INET
                _ArgumentComparison(0, 6, 10, 0),  # domain > AF_INET6
                *(_ArgumentComparison(0, 4, domain, 0) for domain in range(3, 10)),
                *(_ArgumentComparison(1, 7, 15, kind) for kind in range(16) if kind != 1),
                _ArgumentComparison(2, 6, 6, 0),  # protocol > IPPROTO_TCP
                *(_ArgumentComparison(2, 4, protocol, 0) for protocol in range(1, 6)),
            ]
            # Anonymous local wakeup channels (e.g. asyncio) carry no path or
            # remote endpoint. Only AF_UNIX/SOCK_STREAM/protocol 0 is admitted.
            pair_rules = [
                _ArgumentComparison(0, 1, 1, 0),
                *(_ArgumentComparison(1, 7, 15, kind) for kind in range(16) if kind != 1),
                _ArgumentComparison(2, 1, 0, 0),
            ]
            for syscall, rules in ((socket_number, socket_rules), (pair_number, pair_rules)):
                for comparison in rules:
                    if (
                        lib.seccomp_rule_add_array(
                            context, 0x00050001, syscall, 1, ctypes.byref(comparison)
                        )
                        != 0
                    ):
                        raise CapabilityUnavailableError("debugger IPC rule compilation failed")
        if private_owner_browser_ipc:
            # This profile is not an admission by itself. The owner launch
            # must prove a fresh loopback-only netns, no inherited host
            # network FDs, restricted mounts and zero capabilities. Permit
            # only native AF_UNIX browser IPC, TCP streams and local
            # NETLINK_ROUTE queries; no UDP, raw Internet sockets, packet
            # sockets or arbitrary socket families.
            def owner_one(comparison: _ArgumentComparison) -> tuple[_ArgumentComparison, ...]:
                return (comparison,)

            owner_rules: list[tuple[_ArgumentComparison, ...]] = [
                owner_one(_ArgumentComparison(0, 2, 1, 0)),
                owner_one(_ArgumentComparison(0, 6, 16, 0)),
                *(
                    owner_one(_ArgumentComparison(0, 4, family, 0))
                    for family in (*range(3, 10), *range(11, 16))
                ),
            ]
            for family in (2, 10):
                owner_rules.extend(
                    (_ArgumentComparison(0, 4, family, 0), _ArgumentComparison(1, 7, 15, kind))
                    for kind in range(16)
                    if kind != 1
                )
                owner_rules.extend(
                    [
                        (_ArgumentComparison(0, 4, family, 0), _ArgumentComparison(2, 6, 6, 0)),
                        *(
                            (
                                _ArgumentComparison(0, 4, family, 0),
                                _ArgumentComparison(2, 4, protocol, 0),
                            )
                            for protocol in range(1, 6)
                        ),
                    ]
                )
            owner_rules.extend(
                (_ArgumentComparison(0, 4, 16, 0), _ArgumentComparison(1, 7, 15, kind))
                for kind in range(16)
                if kind not in (2, 3)
            )
            owner_rules.append((_ArgumentComparison(0, 4, 16, 0), _ArgumentComparison(2, 1, 0, 0)))
            owner_pair_rules = [owner_one(_ArgumentComparison(0, 1, 1, 0))]
            for syscall, owner_rule_set in (
                (b"socket", owner_rules),
                (b"socketpair", owner_pair_rules),
            ):
                number = lib.seccomp_syscall_resolve_name(syscall)
                if number < 0:
                    raise CapabilityUnavailableError("Native owner browser IPC syscall unavailable")
                for comparisons in owner_rule_set:
                    array = (_ArgumentComparison * len(comparisons))(*comparisons)
                    if (
                        lib.seccomp_rule_add_array(
                            context, 0x00050001, number, len(comparisons), array
                        )
                        != 0
                    ):
                        raise CapabilityUnavailableError(
                            "Native owner browser IPC rule compilation failed"
                        )
        if private_model_ipc:
            # Gloo calls getifaddrs even for a singleton loopback engine. Permit
            # NETLINK_ROUTE only within the caller's private net/user namespace;
            # capabilities remain empty. Raw IP/packet and UDP stay denied.
            def one(comparison: _ArgumentComparison) -> tuple[_ArgumentComparison, ...]:
                return (comparison,)

            model_socket_rules: list[tuple[_ArgumentComparison, ...]] = [
                one(_ArgumentComparison(0, 2, 1, 0)),
                one(_ArgumentComparison(0, 6, 16, 0)),
                *(
                    one(_ArgumentComparison(0, 4, model_family, 0))
                    for model_family in (*range(3, 10), *range(11, 16))
                ),
            ]
            # Exact domain branches avoid the overlapping NE-domain decision
            # trees that make older libseccomp versions expand exponentially.
            for model_family, allowed_kind in ((1, 1), (2, 1), (10, 1), (16, 3)):
                model_socket_rules.extend(
                    (
                        _ArgumentComparison(0, 4, model_family, 0),
                        _ArgumentComparison(1, 7, 15, kind),
                    )
                    for kind in range(16)
                    if kind != allowed_kind
                )
                if model_family in (1, 16):
                    model_socket_rules.append(
                        (
                            _ArgumentComparison(0, 4, model_family, 0),
                            _ArgumentComparison(2, 1, 0, 0),
                        )
                    )
                else:
                    model_socket_rules.extend(
                        [
                            (
                                _ArgumentComparison(0, 4, model_family, 0),
                                _ArgumentComparison(2, 6, 6, 0),
                            ),
                            *(
                                (
                                    _ArgumentComparison(0, 4, model_family, 0),
                                    _ArgumentComparison(2, 4, protocol, 0),
                                )
                                for protocol in range(1, 6)
                            ),
                        ]
                    )
            model_pair_rules = [
                one(_ArgumentComparison(0, 1, 1, 0)),
                *(one(_ArgumentComparison(1, 7, 15, kind)) for kind in range(16) if kind != 1),
                one(_ArgumentComparison(2, 1, 0, 0)),
            ]
            for syscall, model_rules in (
                (b"socket", model_socket_rules),
                (b"socketpair", model_pair_rules),
            ):
                number = lib.seccomp_syscall_resolve_name(syscall)
                if number < 0:
                    raise CapabilityUnavailableError("Inference IPC syscall unavailable")
                for comparisons in model_rules:
                    array = (_ArgumentComparison * len(comparisons))(*comparisons)
                    if (
                        lib.seccomp_rule_add_array(
                            context, 0x00050001, number, len(comparisons), array
                        )
                        != 0
                    ):
                        raise CapabilityUnavailableError("Inference IPC rule compilation failed")
        # clone3 carries flags behind a pointer, which classic seccomp cannot
        # inspect. ENOSYS makes supported libc runtimes fall back to clone.
        clone3 = lib.seccomp_syscall_resolve_name(b"clone3")
        if clone3 >= 0 and lib.seccomp_rule_add(context, 0x00050026, clone3, 0) != 0:
            raise CapabilityUnavailableError("clone3 policy could not be compiled")
        clone = lib.seccomp_syscall_resolve_name(b"clone")
        if clone < 0:
            raise CapabilityUnavailableError("native clone policy is unavailable")
        if private_owner_chromium_nested:
            unshare = lib.seccomp_syscall_resolve_name(b"unshare")
            only_newuser = _ArgumentComparison(0, 1, 0x10000000, 0)  # SCMP_CMP_NE
            if (
                unshare < 0
                or lib.seccomp_rule_add_array(
                    context, 0x00050001, unshare, 1, ctypes.byref(only_newuser)
                )
                != 0
            ):
                raise CapabilityUnavailableError("Nested Chromium unshare policy failed")
        for flag in _NAMESPACE_CLONE_FLAGS:
            if private_owner_chromium_nested and flag in (
                0x10000000,
                0x20000000,
                0x40000000,  # USER, PID, NET
            ):
                # These are *new nested* namespaces, never a join. Seccomp
                # still denies setns, mount, ptrace and all other namespace
                # flags, and the outer launch drops every initial capability.
                continue
            comparison = _ArgumentComparison(0, 7, flag, flag)  # SCMP_CMP_MASKED_EQ
            if (
                lib.seccomp_rule_add_array(context, 0x00050001, clone, 1, ctypes.byref(comparison))
                != 0
            ):
                raise CapabilityUnavailableError("namespace clone policy could not be compiled")
        fd = os.memfd_create("potbot-seccomp", flags=os.MFD_CLOEXEC)
        if lib.seccomp_export_bpf(context, fd) != 0:
            raise CapabilityUnavailableError("seccomp policy could not be exported")
        os.lseek(fd, 0, os.SEEK_SET)
        return fd
    except BaseException:
        if fd >= 0:
            os.close(fd)
        raise
    finally:
        lib.seccomp_release(context)


@dataclass(frozen=True, slots=True)
class IsolationLaunch:
    argv: tuple[str, ...]
    pass_fds: tuple[int, ...]
    identity: str


def require_isolated_launch(
    launch: IsolationLaunch, command: tuple[str, ...], status_fd: int, *, shared: bool = False
) -> None:
    """Reject direct argv or a substituted launcher before handing off any process.

    All local adapters, including Xpra and the monitored workers, preserve
    the same outer resource limits and inner seccomp/status suffix.
    """
    message = "A qualified workspace sandbox is required before dispatch"
    if type(launch) is not IsolationLaunch or not command:
        raise CapabilityUnavailableError(message)
    args = launch.argv
    fds = launch.pass_fds
    size = len(command)
    options = args[12 : -size - 7]
    private_browser = False
    if "XDG_CONFIG_HOME" in options and shared:
        from potbot.tools.browser_local_ipc import browser_private_environment_admitted

        private_browser = browser_private_environment_admitted(options, command)
    if (
        len(args) < size + 19
        or args[0] not in {"/usr/bin/prlimit", "/bin/prlimit"}
        or any(
            not arg.startswith(prefix) or not arg[len(prefix) :].isdecimal()
            for arg, prefix in zip(
                args[1:5], ("--as=", "--cpu=", "--fsize=", "--nofile="), strict=True
            )
        )
        or args[5] != "--"
        or args[6] not in {"/usr/bin/bwrap", "/bin/bwrap"}
        or args[7:12]
        != ("--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL")
        or len(fds) < 2
        or fds[0] == status_fd
        or status_fd not in fds
        or args[-size - 7] != "--chdir"
        or args[-size - 5 :]
        != ("--seccomp", str(fds[0]), "--json-status-fd", str(status_fd), "--", *command)
        or "--" in args[7 : -size - 1]
        or "--share-net" in args[7 : -size - 1]
        or not valid_environment_options(options, shared=shared, private_browser=private_browser)
    ):
        raise CapabilityUnavailableError(message)


class BubblewrapBackend:
    """One qualified backend; absence or setup failure never launches on the host."""

    def __init__(self, executable: Path | None = None, prlimit: Path | None = None) -> None:
        self.executable = executable or Path(
            shutil.which("bwrap", path="/usr/bin:/bin") or "/unavailable/bwrap"
        )
        self.prlimit = prlimit or Path(
            shutil.which("prlimit", path="/usr/bin:/bin") or "/unavailable/prlimit"
        )

    def prepare(
        self,
        *,
        argv: tuple[str, ...],
        workspace_root: Path,
        cwd: Path,
        read_only_roots: tuple[Path, ...],
        writable_roots: tuple[Path, ...],
        sandbox_root: Path,
        status_fd: int,
        memory_bytes: int,
        cpu_seconds: int,
        max_file_bytes: int,
        max_open_files: int,
        ipc_profile: str = "none",
        read_only_workspace: bool = False,
    ) -> IsolationLaunch:
        if ipc_profile not in {"none", "private-loopback-v1"}:
            raise InvalidInputError("Unknown explicit IPC isolation profile")
        if (
            platform.system() != "Linux"
            or platform.machine() not in {"x86_64", "aarch64"}
            or not all(
                path.is_file() and os.access(path, os.X_OK)
                for path in (self.executable, self.prlimit)
            )
        ):
            raise CapabilityUnavailableError("qualified bubblewrap isolation is unavailable")
        root = workspace_root.resolve(strict=True)
        sandbox = sandbox_root.resolve(strict=True)
        work = cwd.resolve(strict=True)
        if not root.is_dir() or not work.is_relative_to(root) or not root.is_relative_to(sandbox):
            raise InvalidInputError("working directory is outside the registered workspace sandbox")
        roots: list[Path] = []
        for path in (*runtime_roots(), *read_only_roots):
            absolute = path.absolute()
            resolved = absolute.resolve(strict=True)
            if resolved == Path("/") or root.is_relative_to(resolved):
                raise InvalidInputError("read-only mounts must not expose a candidate ancestor")
            if not resolved.is_file() and not resolved.is_dir():
                raise InvalidInputError("read-only mount is not a regular asset")
            if absolute not in roots:
                roots.append(absolute)
        writable: list[Path] = []
        for path in writable_roots:
            resolved = path.resolve(strict=True)
            if not resolved.is_dir() or not resolved.is_relative_to(sandbox):
                raise InvalidInputError(
                    "writable mounts must be directories inside the workspace sandbox"
                )
            if resolved == root or root.is_relative_to(resolved) or resolved.is_relative_to(root):
                raise InvalidInputError(
                    "writable support mounts must be separate from the candidate tree"
                )
            if resolved not in writable:
                writable.append(resolved)
        seccomp = _seccomp_fd(private_loopback_ipc=ipc_profile == "private-loopback-v1")
        try:
            arguments = [
                str(self.prlimit),
                f"--as={memory_bytes}",
                f"--cpu={cpu_seconds}",
                f"--fsize={max_file_bytes}",
                f"--nofile={max_open_files}",
                "--",
                str(self.executable),
                "--unshare-all",
                "--die-with-parent",
                "--new-session",
                "--cap-drop",
                "ALL",
                "--dir",
                "/proc",
                "--dev",
                "/dev",
                "--tmpfs",
                "/tmp",
                "--dir",
                "/run",
                "--hostname",
                "potbot",
            ]
            arguments.extend(
                ("--ro-bind" if read_only_workspace else "--bind", str(root), str(root))
            )
            for path in writable:
                arguments.extend(("--bind", str(path), str(path)))
            for path in roots:
                arguments.extend(("--ro-bind", str(path), str(path)))
            arguments.extend(
                (
                    *guest_defaults(),
                    "--chdir",
                    str(work),
                    "--seccomp",
                    str(seccomp),
                    "--json-status-fd",
                    str(status_fd),
                    "--",
                )
            )
            arguments.extend(argv)
            identity = content_hash(
                {
                    "backend": "bubblewrap-seccomp-v3",
                    "guest_defaults": guest_defaults(),
                    "binary_sha256": hashlib.sha256(self.executable.read_bytes()).hexdigest(),
                    "prlimit_sha256": hashlib.sha256(self.prlimit.read_bytes()).hexdigest(),
                    "roots": [str(p) for p in roots],
                    "writable_root": str(root),
                    **({"read_only_workspace": True} if read_only_workspace else {}),
                    "writable_support_roots": [str(p) for p in writable],
                    "sandbox_root": str(sandbox),
                    "network": "private-namespace-tcp" if ipc_profile != "none" else "deny",
                    "ipc_profile": ipc_profile,
                    "denied_syscalls": tuple(
                        name
                        for name in _DENIED_SYSCALLS
                        if ipc_profile == "none" or name not in _PRIVATE_IPC_SYSCALLS
                    ),
                    "namespace_clone_flags": _NAMESPACE_CLONE_FLAGS,
                    "clone3_policy": "enosys",
                    "memory_bytes_per_process": memory_bytes,
                    "cpu_seconds_per_process": cpu_seconds,
                    "file_bytes_per_file": max_file_bytes,
                    "open_files_per_process": max_open_files,
                }
            )
            return IsolationLaunch(tuple(arguments), (seccomp, status_fd), identity)
        except BaseException:
            os.close(seccomp)
            raise
