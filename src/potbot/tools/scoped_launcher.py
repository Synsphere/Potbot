"""Socket-activated Linux worker launcher. The user service holds no capabilities."""

from __future__ import annotations

import hashlib
import json
import os
import re
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from uuid import UUID

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools.connection_backoff import retry_before_dispatch, transient_connection_error
from potbot.tools.sandbox_environment import launcher_environment
from potbot.tools.scoped_taskstats import (
    ScopedTaskstatsClient,
    _cgroup_identity,
    serve_scoped_taskstats,
)

DEFAULT_SOCKET = Path("/run/potbot-scoped-worker.sock")
WSL_DRIVER_SHARE = "/usr/lib/wsl/drivers"
_WSL_INFRASTRUCTURE_SHARES = (
    WSL_DRIVER_SHARE,
    "/usr/lib/wsl/lib",
    "/init",
)
_WSL_INFRASTRUCTURE_PREFIXES = ("/mnt/wslg",)
_MODULE = "potbot.tools.scoped_launcher"
_PACKET = 128 * 1024
_MAX_FDS = 8
# Allocation includes systemd activation, namespace creation and executable
# imports. The broker must outlive the collector handshake and proxy startup.
_LAUNCH_CONNECT_SECONDS = 12.0
_LAUNCH_ALLOCATION_SECONDS = 35.0
_LAUNCH_PROXY_SECONDS = 55.0
_LAUNCH_REQUEST_SECONDS = 15.0
# Only the independent accounting process survives this post-exit window.
# A stopped guest never gets extra execution authority or a success receipt.
_POST_EXIT_COLLECTOR_RETENTION_SECONDS = 120


def _peer(channel: socket.socket) -> tuple[int, int, int]:
    return struct.unpack("iII", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))


def _send(channel: socket.socket, request: dict[str, Any], fds: tuple[int, ...] = ()) -> None:
    data = json.dumps(request, ensure_ascii=True, allow_nan=False).encode("ascii")
    if len(data) > _PACKET or socket.send_fds(channel, [data], fds) != len(data):
        raise CapabilityUnavailableError("Scoped launcher request exceeded its bound")


def _receive(
    channel: socket.socket, resources: ExitStack, max_fds: int = 0
) -> tuple[dict[str, Any], list[int]]:
    data, fds, flags, _ = socket.recv_fds(channel, _PACKET, max_fds, socket.MSG_CMSG_CLOEXEC)
    for fd in fds:
        resources.callback(os.close, fd)
    if not data or flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC):
        raise CapabilityUnavailableError("Scoped launcher channel closed or truncated")
    value = json.loads(data)
    if type(value) is not dict:
        raise CapabilityUnavailableError("Invalid scoped launcher message")
    return value, fds


def check_endpoint(path: Path) -> None:
    try:
        info = path.lstat()
        parent = path.parent.stat()
        if (
            not path.is_absolute()
            or path.resolve(strict=True) != path
            or not stat.S_ISSOCK(info.st_mode)
            or info.st_uid != 0
            or parent.st_uid != 0
            or parent.st_mode & 0o022
        ):
            raise ValueError
    except (OSError, ValueError) as exc:
        raise CapabilityUnavailableError(
            "Administrator-owned scoped worker launcher unavailable"
        ) from exc


def _connect_launcher(endpoint: Path) -> socket.socket:
    """Retry socket activation before sending any allocation request."""

    def attempt(remaining: float) -> socket.socket:
        check_endpoint(endpoint)
        channel = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            channel.settimeout(min(2.0, remaining))
            channel.connect(str(endpoint))
            if _peer(channel)[1] != 0:
                raise CapabilityUnavailableError("Scoped worker launcher has an untrusted owner")
            return channel
        except BaseException:
            channel.close()
            raise

    def retryable(error: BaseException) -> bool:
        # check_endpoint wraps OSError; only a missing endpoint may be retried.
        if isinstance(error, CapabilityUnavailableError):
            return isinstance(error.__cause__, FileNotFoundError)
        return transient_connection_error(error)

    try:
        return retry_before_dispatch(attempt, budget=_LAUNCH_CONNECT_SECONDS, retryable=retryable)
    except (OSError, ValueError) as exc:
        raise CapabilityUnavailableError("Scoped worker launcher connection unavailable") from exc


class ScopedWorkerLaunch:
    """Allocate a per-run auditor and carry the sandbox launch over its control socket."""

    def __init__(self, endpoint: Path, worker_id: UUID, *, probe: bool = False) -> None:
        self.channel = _connect_launcher(endpoint)
        try:
            # From here on, exactly one allocation is sent. A lost reply is
            # indeterminate; do not resend or create a second auditor.
            deadline = time.monotonic() + _LAUNCH_ALLOCATION_SECONDS
            self.channel.settimeout(_LAUNCH_ALLOCATION_SECONDS)
            request: dict[str, Any] = {"worker_id": str(worker_id)}
            if probe:
                request["probe"] = True
            _send(self.channel, request)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("scoped launcher allocation deadline")
            self.channel.settimeout(remaining)
            with ExitStack() as resources:
                response, fds = _receive(self.channel, resources, 1)
                if set(response) != {"pid_namespace"} or len(fds) != 1:
                    raise CapabilityUnavailableError(
                        "Scoped worker launcher did not allocate a run"
                    )
                self.collector = ScopedTaskstatsClient(
                    socket.socket(fileno=os.dup(fds[0])),
                    worker_id,
                    pid_namespace=response["pid_namespace"],
                )
        except (OSError, ValueError, TypeError) as exc:
            self.channel.close()
            raise CapabilityUnavailableError("Scoped worker launch allocation failed") from exc
        except BaseException:
            self.channel.close()
            raise

    def command(self, argv: tuple[str, ...], pass_fds: tuple[int, ...]) -> tuple[str, ...]:
        return (
            sys.executable,
            "-I",
            "-m",
            _MODULE,
            "proxy",
            str(self.channel.fileno()),
            ",".join(map(str, pass_fds)),
            *argv,
        )

    def close(self) -> None:
        self.channel.close()

    def confirm_probe(self, cgroup: Path, join_sha256: str) -> None:
        self.collector.open(cgroup)
        if not self.collector.healthy:
            raise CapabilityUnavailableError("Scoped TASKSTATS probe did not stay live")
        self.collector.close()
        try:
            _send(self.channel, {"probe": "complete"})
            with ExitStack() as resources:
                response, _ = _receive(self.channel, resources)
            if response != {"probe": "complete", "join_sha256": join_sha256}:
                raise CapabilityUnavailableError("Scoped worker probe did not verify its helper")
        except (OSError, ValueError) as exc:
            raise CapabilityUnavailableError(
                "Scoped worker probe could not confirm shutdown"
            ) from exc


def _proxy(fd: int, targets: list[int], argv: list[str]) -> int:
    with socket.socket(fileno=fd) as channel, ExitStack() as resources:
        channel.setblocking(True)
        # The monitor authenticates the broker before handing this connection down.
        if _peer(channel)[1] != 0:
            return 125
        _send(
            channel,
            {"argv": argv, "targets": targets},
            (0, 1, 2, *targets),
        )
        # Only the scoped child should keep the worker's stdio and status pipe open.
        for descriptor in (0, 1, 2, *targets):
            os.close(descriptor)
        response, _ = _receive(channel, resources)
        code = response.get("exit")
        if set(response) != {"exit"} or type(code) is not int or not -64 <= code <= 255:
            return 125
        return code if code >= 0 else 128 - code


def _credentials(
    uid: int,
    gid: int,
    capability: str = "-all",
    *,
    supplementary_gids: tuple[int, ...] = (),
) -> list[str]:
    if any(type(value) is not int or value <= 0 for value in supplementary_gids) or len(
        set(supplementary_gids)
    ) != len(supplementary_gids):
        raise CapabilityUnavailableError("Invalid scoped launcher supplementary groups")
    group_args = (
        ["--groups=" + ",".join(str(value) for value in supplementary_gids)]
        if supplementary_gids
        else ["--clear-groups"]
    )
    return [
        "/usr/bin/setpriv",
        f"--reuid={uid}",
        f"--regid={gid}",
        *group_args,
        "--no-new-privs",
        f"--bounding-set={capability}",
        f"--inh-caps={capability}",
        f"--ambient-caps={capability}",
        "--",
    ]


def _worker_exec(spec_fd: int, received: list[int]) -> None:
    import fcntl

    if os.geteuid() == 0:
        raise CapabilityUnavailableError("Scoped worker must run under its controller UID")
    with os.fdopen(spec_fd, "rb") as reader:
        spec = json.load(reader)
    targets = spec["targets"]
    copies = [
        fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, max(targets, default=2) + 1) for fd in received
    ]
    for fd in received:
        os.close(fd)
    for source, target in zip(copies, targets, strict=True):
        os.dup2(source, target)
        os.close(source)
    os.execve(spec["argv"][0], spec["argv"], launcher_environment())


def _windows_filesystem_mounts(mountinfo: str) -> tuple[str, ...]:
    mounts: list[str] = []
    for row in mountinfo.splitlines():
        before, separator, after = row.partition(" - ")
        fields = before.split()
        filesystem = after.split(" ", 1)[0].casefold() if separator else ""
        if len(fields) >= 5 and filesystem in {"9p", "drvfs"}:
            # /proc mountinfo escapes whitespace and backslashes using octal.
            # Decode only its defined escapes; argv remains an unshelled path.
            mountpoint = re.sub(
                r"\\(040|011|012|134)", lambda match: chr(int(match.group(1), 8)), fields[4]
            )
            if not mountpoint.startswith("/") or "\x00" in mountpoint:
                raise CapabilityUnavailableError("Invalid Windows mountpoint in worker scope")
            mounts.append(mountpoint)
    return tuple(mounts)


def _known_wsl_infrastructure_mount(mountpoint: str) -> bool:
    if mountpoint in _WSL_INFRASTRUCTURE_SHARES:
        return True
    # WSL propagates other distributions' shared mounts below this bridge.
    # Detach only in the worker's private namespace; preserve the peer's mount.
    if mountpoint.startswith("/mnt/wsl/"):
        return True
    return any(
        mountpoint == prefix or mountpoint.startswith(prefix + "/")
        for prefix in _WSL_INFRASTRUCTURE_PREFIXES
    )


def _detach_wsl_infrastructure_shares(mounts: Path) -> None:
    candidates = [
        mountpoint
        for mountpoint in _windows_filesystem_mounts(mounts.read_text())
        if _known_wsl_infrastructure_mount(mountpoint)
    ]
    for mountpoint in sorted(candidates, key=lambda value: value.count("/"), reverse=True):
        subprocess.run(
            ["/usr/bin/umount", "--", mountpoint],
            env=launcher_environment(),
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    remaining = _windows_filesystem_mounts(mounts.read_text())
    if remaining:
        raise CapabilityUnavailableError("Windows filesystems are visible inside the worker scope")


def _validate_worker(request: dict[str, Any], fds: list[int]) -> list[int]:
    if set(request) != {"argv", "targets"}:
        raise CapabilityUnavailableError("Invalid scoped worker launch")
    argv, targets = request["argv"], request["targets"]
    if (
        type(argv) is not list
        or not argv
        or not all(isinstance(arg, str) for arg in argv)
        or not os.path.isabs(argv[0])
        or type(targets) is not list
        or len(targets) > _MAX_FDS
        or any(type(fd) is not int or not 3 <= fd < 65536 for fd in targets)
        or len(set(targets)) != len(targets)
        or len(fds) != len(targets) + 3
    ):
        raise CapabilityUnavailableError("Invalid scoped worker command or descriptors")
    return targets


def _stop_scoped_tracees(cgroup_fd: int, tracer: subprocess.Popen[bytes]) -> None:
    """Stop only this leaf's tracees; retain strace until it records their exits."""
    deadline = time.monotonic() + 5
    while tracer.poll() is None:
        fd = os.open("cgroup.procs", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=cgroup_fd)
        try:
            raw = os.read(fd, 65537)
        finally:
            os.close(fd)
        tokens = raw.split()
        if len(raw) > 65536 or any(not token.isdigit() or int(token) <= 1 for token in tokens):
            raise CapabilityUnavailableError("Scoped guest process membership is invalid")
        # cgroup.procs reports PIDs in this launcher's private PID namespace.
        # The bound directory excludes the supervisor and independent auditor.
        for pid in sorted({int(token) for token in tokens} - {tracer.pid}):
            try:
                process = os.pidfd_open(pid)
            except ProcessLookupError:
                continue
            try:
                try:
                    signal.pidfd_send_signal(process, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            finally:
                os.close(process)
        if time.monotonic() >= deadline:
            raise CapabilityUnavailableError("Scoped trace shutdown exceeded its deadline")
        time.sleep(0.01)
    tracer.wait(timeout=5)


def _finish_scoped_worker(
    channel: socket.socket,
    worker: subprocess.Popen[bytes],
    auditor: subprocess.Popen[bytes],
    cgroup_fd: int,
    worker_exit: int,
    auditor_exit: int,
) -> None:
    """Stop a disconnected guest while retaining its independent exit collector."""
    ready, _, _ = select.select([channel, worker_exit, auditor_exit], [], [])
    if auditor_exit in ready and worker_exit not in ready:
        raise CapabilityUnavailableError("Scoped worker lost its collector")

    def stop_owned_guest() -> None:
        # The directory descriptor was bound to this run before exec. A lost
        # proxy never authorizes replay or stopping another cgroup.
        _stop_scoped_tracees(cgroup_fd, worker)

    disconnected = channel in ready
    if disconnected:
        stop_owned_guest()
    elif worker_exit not in ready:
        raise CapabilityUnavailableError("Scoped worker exit is unconfirmed")
    else:
        worker.wait()
    if not disconnected:
        try:
            _send(channel, {"exit": worker.returncode})
        except (OSError, CapabilityUnavailableError):
            # Cancellation can close the proxy between select and the reply.
            # Keep TASKSTATS available for the controller's stop accounting.
            stop_owned_guest()
    # The controller reaps its proxy, seals traces, requests kernel coverage,
    # then closes this collector. Trace sealing and durable receipt writes can
    # exceed 30 seconds on a pressured WSL disk even after every tracee exits.
    # Retain the passive auditor long enough to verify exact kernel coverage;
    # a timeout still fails closed and the broker finally kills the auditor.
    try:
        audit_exit = auditor.wait(timeout=_POST_EXIT_COLLECTOR_RETENTION_SECONDS)
    except subprocess.TimeoutExpired:
        raise CapabilityUnavailableError(
            "Scoped worker collector retention deadline exceeded"
        ) from None
    if audit_exit != 0:
        raise CapabilityUnavailableError("Scoped worker collector exited unsuccessfully")


def _scope(
    channel: socket.socket,
    leaf: Path,
    uid: int,
    gid: int,
    auditor_uid: int,
    auditor_gid: int,
    join: Path,
    parent_namespaces: tuple[str, str],
    *,
    probe: bool = False,
) -> None:
    if os.getpid() != 1 or os.geteuid() != 0:
        raise CapabilityUnavailableError("Scoped launcher requires a private PID namespace")
    mounts = Path("/proc/self/mountinfo")
    _detach_wsl_infrastructure_shares(mounts)
    identity = _cgroup_identity(leaf)
    worker: subprocess.Popen[bytes] | None = None
    auditor: subprocess.Popen[bytes] | None = None
    with ExitStack() as resources:
        first, second = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        resources.enter_context(first)
        resources.enter_context(second)
        cgroup_fd = os.open(leaf, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        resources.callback(os.close, cgroup_fd)
        info = os.fstat(cgroup_fd)
        if identity != [info.st_dev, info.st_ino]:
            raise CapabilityUnavailableError("Scoped worker cgroup changed")
        try:
            auditor = subprocess.Popen(
                [
                    *_credentials(
                        auditor_uid,
                        auditor_gid,
                        "-all,+net_admin",
                        supplementary_gids=(gid,),
                    ),
                    sys.executable,
                    "-I",
                    "-m",
                    _MODULE,
                    "audit",
                    str(second.fileno()),
                    str(leaf),
                    *parent_namespaces,
                ],
                cwd="/",
                env=launcher_environment(),
                stdin=subprocess.DEVNULL,
                pass_fds=(second.fileno(),),
            )
            second.close()
            _send(channel, {"pid_namespace": os.readlink("/proc/self/ns/pid")}, (first.fileno(),))
            first.close()
            channel.settimeout(_LAUNCH_PROXY_SECONDS)
            if probe:
                request, _ = _receive(channel, resources)
                if (
                    request != {"probe": "complete"}
                    or auditor.wait(timeout=5) != 0
                    or _cgroup_identity(leaf) != identity
                ):
                    raise CapabilityUnavailableError(
                        "Scoped worker probe did not shut down cleanly"
                    )
                with join.open("rb") as helper:
                    helper_digest = hashlib.file_digest(helper, "sha256").hexdigest()
                _send(channel, {"probe": "complete", "join_sha256": helper_digest})
                return
            with ExitStack() as descriptors:
                request, fds = _receive(channel, descriptors, _MAX_FDS + 3)
                _validate_worker(request, fds)
                if _cgroup_identity(leaf) != identity:
                    raise CapabilityUnavailableError("Scoped worker cgroup changed before exec")
                from potbot.tools.browser_memory_limits import (
                    enforce_browser_memory,
                    provision_browser_memory_controls,
                )

                # Only this root broker may take custody of the exact bound, empty
                # browser leaf's kernel memory controls. The keeper remains delegated.
                argv = tuple(request["argv"])
                provision_browser_memory_controls(
                    cgroup_fd, argv, delegated_uid=uid, delegated_gid=gid
                )
                # Enforce resident/swap ceilings before any child joins the leaf.
                enforce_browser_memory(cgroup_fd, argv)
                if _cgroup_identity(leaf) != identity:
                    raise CapabilityUnavailableError("Scoped worker cgroup changed before exec")
                spec = os.memfd_create("potbot-worker-command", os.MFD_CLOEXEC)
                descriptors.callback(os.close, spec)
                with os.fdopen(os.dup(spec), "wb") as writer:
                    writer.write(json.dumps(request, ensure_ascii=True).encode("ascii"))
                os.lseek(spec, 0, os.SEEK_SET)
                worker = subprocess.Popen(
                    [
                        str(join),
                        str(leaf),
                        "--",
                        *_credentials(uid, gid),
                        sys.executable,
                        "-I",
                        "-m",
                        _MODULE,
                        "exec",
                        str(spec),
                        *map(str, fds[3:]),
                    ],
                    cwd="/",
                    env=launcher_environment(),
                    stdin=fds[0],
                    stdout=fds[1],
                    stderr=fds[2],
                    pass_fds=(spec, *fds[3:]),
                )
            for child in (worker, auditor):
                pidfd = os.pidfd_open(child.pid)
                resources.callback(os.close, pidfd)
                if child is worker:
                    worker_exit = pidfd
                else:
                    auditor_exit = pidfd
            _finish_scoped_worker(channel, worker, auditor, cgroup_fd, worker_exit, auditor_exit)
        finally:
            if worker is not None and worker.poll() is None:
                with os.fdopen(os.open("cgroup.kill", os.O_WRONLY, dir_fd=cgroup_fd), "wb") as kill:
                    kill.write(b"1\n")
                worker.kill()
                worker.wait(timeout=5)
            if auditor is not None and auditor.poll() is None:
                auditor.kill()
                auditor.wait(timeout=5)


def _accept(
    root: Path,
    join: Path,
    uid: int,
    gid: int,
    auditor_uid: int,
    auditor_gid: int,
) -> int:
    if (
        os.geteuid() != 0
        or min(uid, gid, auditor_uid, auditor_gid) <= 0
        or uid == auditor_uid
        or gid == auditor_gid
    ):
        raise CapabilityUnavailableError("Invalid privileged launcher configuration")
    if (
        not root.is_relative_to("/sys/fs/cgroup")
        or root == Path("/sys/fs/cgroup")
        or root.resolve(strict=True) != root
        or root.stat().st_uid != uid
        or join.resolve(strict=True) != join
        or any(
            path.stat().st_uid != 0 or path.stat().st_mode & 0o022 for path in (join, *join.parents)
        )
    ):
        raise CapabilityUnavailableError("Scoped worker launcher provisioning is unavailable")
    # systemd delivers the accepted socket on stdin. Preserve a separate
    # descriptor across unshare, where stdin is explicitly replaced.
    with (
        socket.fromfd(0, socket.AF_UNIX, socket.SOCK_SEQPACKET) as channel,
        ExitStack() as resources,
    ):
        if _peer(channel)[1:] != (uid, gid):
            raise CapabilityUnavailableError("Scoped worker launch peer is not the configured user")
        channel.settimeout(_LAUNCH_REQUEST_SECONDS)
        request, _ = _receive(channel, resources)
        probe = set(request) == {"worker_id", "probe"} and request["probe"] is True
        if not probe and set(request) != {"worker_id"}:
            raise CapabilityUnavailableError("Invalid scoped worker allocation")
        worker_id = UUID(request["worker_id"])
        leaf = root / worker_id.hex
        if leaf.lstat().st_uid != uid:
            raise CapabilityUnavailableError("Worker cgroup ownership mismatch")
        return subprocess.run(
            [
                "/usr/bin/unshare",
                "--fork",
                "--kill-child",
                "--pid",
                "--net",
                "--mount",
                "--propagation",
                "private",
                "--mount-proc",
                sys.executable,
                "-I",
                "-m",
                _MODULE,
                "scope",
                str(channel.fileno()),
                str(leaf),
                str(uid),
                str(gid),
                str(auditor_uid),
                str(auditor_gid),
                str(join),
                os.readlink("/proc/self/ns/pid"),
                os.readlink("/proc/self/ns/net"),
                *(["probe"] if probe else []),
            ],
            cwd="/",
            env=launcher_environment(),
            stdin=subprocess.DEVNULL,
            pass_fds=(channel.fileno(),),
        ).returncode


def main() -> int:
    try:
        match sys.argv[1:]:
            case ["proxy", fd, raw_fds, *argv]:
                return _proxy(int(fd), [int(x) for x in raw_fds.split(",") if x], argv)
            case ["exec", fd, *received]:
                _worker_exec(int(fd), [int(x) for x in received])
            case [
                "scope",
                fd,
                leaf,
                uid,
                gid,
                auditor_uid,
                auditor_gid,
                join,
                pid_ns,
                net_ns,
                *mode,
            ] if mode in (
                [],
                ["probe"],
            ):
                with socket.socket(fileno=int(fd)) as channel:
                    _scope(
                        channel,
                        Path(leaf),
                        int(uid),
                        int(gid),
                        int(auditor_uid),
                        int(auditor_gid),
                        Path(join),
                        (pid_ns, net_ns),
                        probe=bool(mode),
                    )
                return 0
            case ["audit", fd, leaf, pid_ns, net_ns]:
                serve_scoped_taskstats(
                    socket.socket(fileno=int(fd)),
                    UUID(hex=Path(leaf).name),
                    Path(leaf),
                    None,
                    parent_namespaces=(pid_ns, net_ns),
                )
                return 0
            case ["accept", root, join, uid, gid, auditor_uid, auditor_gid]:
                return _accept(
                    Path(root),
                    Path(join),
                    int(uid),
                    int(gid),
                    int(auditor_uid),
                    int(auditor_gid),
                )
            case _:
                raise CapabilityUnavailableError("Invalid scoped launcher operation")
    except CapabilityUnavailableError as error:
        if len(sys.argv) > 1 and sys.argv[1] in {"accept", "scope", "audit"}:
            print(f"Scoped worker {sys.argv[1]}: {error}", file=sys.stderr)
        return 125
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        if len(sys.argv) > 1 and sys.argv[1] in {"accept", "scope", "audit"}:
            print(
                f"Scoped worker {sys.argv[1]}: {type(error).__name__}"
                + (f" errno={error.errno}" if isinstance(error, OSError) else ""),
                file=sys.stderr,
            )
        return 125
    return 125


if __name__ == "__main__":
    raise SystemExit(main())
