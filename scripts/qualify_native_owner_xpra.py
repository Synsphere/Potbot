#!/usr/bin/env python3
"""Disposable Xpra + signed-rootfs native Chromium startup fixture.

No real sign-in, external CONNECT, cookies, or browser instrumentation. The
fixture gateway denies all destinations; success means only an observed
native process/window inside the dedicated private Xpra display.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import secrets
import select
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from uuid import uuid4

from potbot.tools.isolation import _seccomp_fd
from potbot.tools.native_owner_browser import network_namespace_identity
from potbot.tools.temporary import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def terminate(process: subprocess.Popen | None) -> None:
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def retire_fixture_cgroup(group: Path, timeout: float = 12.0) -> bool:
    """Bound the retry to the exact synthetic cgroup; populated is not retired."""
    if group.parent != Path("/sys/fs/cgroup") or not re.fullmatch(
        r"potbot-owner-fixture-[a-f0-9]{32}", group.name
    ):
        raise ValueError("Unexpected fixture cgroup")
    if not group.exists():
        return True
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events = dict(line.split() for line in (group / "cgroup.events").read_text().splitlines())
        if events.get("populated") != "0":
            (group / "cgroup.kill").write_text("1")
        else:
            try:
                group.rmdir()
                return True
            except OSError as error:
                if error.errno not in (errno.EBUSY, errno.ENOTEMPTY):
                    raise
        time.sleep(0.1)
    return False


def all_renderer_checks(
    bases: list[tuple[int, dict[str, str], tuple[int, ...]]],
    renderers: list[tuple[int, dict[str, str], tuple[int, ...]]],
) -> tuple[bool, bool, bool]:
    """Require one unambiguous browser baseline and every observed renderer."""
    if len(bases) != 1 or not renderers:
        return False, False, False
    base_filters, base_status, base_ns = bases[0]
    if len(base_ns) != 3 or base_filters <= 0 or base_status.get("Seccomp") != "2":
        return False, False, False
    nested = all(
        len(ns) == 3 and all(a != b for a, b in zip(base_ns, ns, strict=True))
        for _, _, ns in renderers
    )
    extra = all(
        filters > base_filters and status.get("Seccomp") == "2" and status.get("NoNewPrivs") == "1"
        for filters, status, _ in renderers
    )
    try:
        zero_caps = all(int(status.get("CapEff", "1"), 16) == 0 for _, status, _ in renderers)
    except ValueError:
        zero_caps = False
    return nested, extra, zero_caps


def fixture_chromium_role(command: list[bytes], comm: str, state: str) -> str:
    """Classify only a disposable fixture process, without publishing argv."""
    if state.startswith(("Z", "X")):
        return "exited"
    first = command[0] if command else b""
    executable = Path(os.fsdecode(first.split(maxsplit=1)[0])).name if first.strip() else ""
    if executable not in {"chromium", "chrome"} and comm not in {"chromium", "chrome"}:
        return "other"
    if not first:
        return "unknown"
    # Some Chromium child titles coalesce arguments in argv[0]. Only the
    # fixed --type= token is relevant; never export the full title or arguments.
    roles = {arg for word in command for arg in word.split() if arg.startswith(b"--type=")}
    if len(roles) > 1:
        return "unknown"
    if roles:
        return {
            b"--type=renderer": "renderer",
            b"--type=zygote": "zygote",
            b"--type=gpu-process": "gpu",
        }.get(next(iter(roles)), "helper")
    return "browser" if executable in {"chromium", "chrome"} else "unknown"


def fixture_sandbox_evidence(root_pid: int, group: Path | None = None) -> dict[str, bool]:
    """Read kernel metadata of only descendants of this synthetic fixture."""
    parents: dict[int, int] = {}
    for path in Path("/proc").iterdir():
        if not path.name.isdecimal():
            continue
        try:
            tail = (path / "stat").read_text().rsplit(")", 1)[1].split()
            parents[int(path.name)] = int(tail[1])
        except (OSError, ValueError, IndexError):
            continue
    descendants = {root_pid}
    for _ in range(len(parents)):
        update = {pid for pid, parent in parents.items() if parent in descendants} - descendants
        if not update:
            break
        descendants.update(update)
    if group is not None:
        # Only this disposable cgroup, never the production browser group.
        descendants = {int(pid) for pid in (group / "cgroup.procs").read_text().split()}
    bases = []
    renderers = []
    native_flags = True
    browser_seen = False
    renderer_seen = False
    zygote_seen = False
    gpu_seen = False
    unknown_chromium_seen = False
    metadata_unavailable = False
    for pid in descendants:
        proc = Path("/proc") / str(pid)
        try:
            command = (proc / "cmdline").read_bytes()[:8192].split(b"\0")
            status = {
                line.partition(":")[0]: line.partition(":")[2].strip()
                for line in (proc / "status").read_text().splitlines()
                if ":" in line
            }
            role = fixture_chromium_role(
                command, (proc / "comm").read_text().strip(), status.get("State", "")
            )
            if role in {"other", "exited"}:
                continue
            if role == "unknown":
                unknown_chromium_seen = True
                continue
            flags = {flag for arg in command for flag in arg.split()}
            if flags.intersection(
                {
                    b"--no-sandbox",
                    b"--disable-namespace-sandbox",
                    b"--disable-seccomp-filter-sandbox",
                }
            ):
                native_flags = False
            zygote_seen |= role == "zygote"
            gpu_seen |= role == "gpu"
            renderer_seen |= role == "renderer"
            browser_seen |= role == "browser"
            if role not in {"browser", "renderer"}:
                continue
            namespaces = tuple(
                (proc / "ns" / part).stat().st_ino for part in ("user", "pid", "net")
            )
            record = (int(status.get("Seccomp_filters", "0")), status, namespaces)
            if role == "renderer":
                renderers.append(record)
            elif role == "browser":
                bases.append(record)
        except (OSError, ValueError):
            metadata_unavailable = True
            continue
    nested, extra_filter, zero_caps = all_renderer_checks(bases, renderers)
    return {
        "browser_process_observed": browser_seen,
        "renderer_process_observed": renderer_seen,
        "zygote_process_observed": zygote_seen,
        "gpu_process_observed": gpu_seen,
        "unclassified_chromium_process_observed": unknown_chromium_seen,
        "fixture_cgroup_accounting": group is not None,
        "renderer_kernel_metadata_unavailable": metadata_unavailable
        or (renderer_seen and not renderers),
        "no_browser_sandbox_disable_flags": native_flags,
        "renderer_nested_user_pid_net": nested,
        "renderer_additional_seccomp_filter": extra_filter,
        "renderer_zero_effective_caps": zero_caps,
        "native_browser_sandbox_verified": (
            native_flags
            and not metadata_unavailable
            and not unknown_chromium_seen
            and nested
            and extra_filter
            and zero_caps
        ),
    }


def verify_immutable_worker(rootfs: Path, expected: str) -> str:
    """Verify exact packaged bytes; signature and rootfs custody are external gates."""
    worker = rootfs / "opt/potbot/native_owner_browser_worker.py"
    if (
        not re.fullmatch(r"[a-f0-9]{64}", expected)
        or worker.resolve(strict=True) != worker
        or not worker.is_file()
    ):
        raise ValueError("Immutable native worker path or pin invalid")
    actual = hashlib.sha256(worker.read_bytes()).hexdigest()
    if actual != expected:
        raise ValueError("Immutable native worker digest differs")
    return actual


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rootfs", type=Path, required=True)
    parser.add_argument("--diagnose-startup", action="store_true")
    parser.add_argument("--private-session-bus", action="store_true")
    parser.add_argument("--native-nesting", action="store_true")
    parser.add_argument("--xvfb-fixture", action="store_true")
    parser.add_argument("--headless-probe", action="store_true")
    parser.add_argument("--software-rendering", action="store_true")
    parser.add_argument("--fixture-cgroup", action="store_true")
    parser.add_argument("--sandbox-status-output", type=Path)
    parser.add_argument("--immutable-worker-sha256")
    parser.add_argument("--fixture-xpra-sha256")
    parser.add_argument("--fixture-join-sha256")
    args = parser.parse_args()
    if args.software_rendering and args.sandbox_status_output is None:
        parser.error("software rendering comparison requires the synthetic status page")
    if args.headless_probe and (not args.diagnose_startup or args.private_session_bus):
        parser.error("headless probe requires the independent diagnostic fixture")
    if args.private_session_bus and not args.diagnose_startup:
        parser.error("private session-bus comparison requires the diagnostic fixture")
    if args.sandbox_status_output is not None and (
        args.diagnose_startup
        or args.sandbox_status_output.exists()
        or not args.sandbox_status_output.parent.is_dir()
    ):
        parser.error("sandbox-status capture requires a new file and no other diagnostic mode")
    immutable = args.immutable_worker_sha256 is not None
    if immutable and (
        not args.native_nesting
        or not args.fixture_cgroup
        or args.xvfb_fixture
        or args.diagnose_startup
        or args.private_session_bus
        or args.headless_probe
        or args.software_rendering
        or args.sandbox_status_output is not None
        or not args.fixture_xpra_sha256
        or not args.fixture_join_sha256
    ):
        parser.error("immutable acceptance requires the ordinary nested Xpra and cgroup fixture")
    rootfs = args.rootfs.resolve(strict=True)
    if immutable:
        verify_immutable_worker(rootfs, args.immutable_worker_sha256)
    for relative in ("usr/bin/chromium", "opt/potbot/browser/bin/python"):
        assert (rootfs / relative).is_file(), relative
    host_device, host_inode = network_namespace_identity()

    with TemporaryDirectory(prefix="potbot-owner-xpra-fixture-", dir=Path("/tmp")) as name:
        fixture = Path(name)
        display = next(
            n
            for n in range(220, 300)
            if not Path(f"/tmp/.X11-unix/X{n}").exists() and not Path(f"/tmp/.X{n}-lock").exists()
        )
        auth = fixture / "Xauthority"
        auth.touch(mode=0o600)
        runtime = fixture / "runtime"
        sockets = fixture / "sockets"
        code = fixture / "code"
        for directory in (runtime, sockets, code):
            directory.mkdir(mode=0o700)
        if not immutable:
            for relative in (
                "tools/native_owner_browser.py",
                "tools/connect_policy.py",
                "domain/errors.py",
            ):
                dest = code / "potbot" / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / "src/potbot" / relative, dest)
            shutil.copyfile(
                ROOT / "src/potbot/tools/native_owner_browser_worker.py", code / "worker.py"
            )
        if args.diagnose_startup:
            # Test-only interception of process stderr, not any browser request.
            # The fixture has no external routes or real account material. The
            # raw bytes never leave the ephemeral private filesystem.
            (code / "diagnostic.py").write_text(
                """import json, subprocess, pathlib, threading, time, worker
original = subprocess.Popen
path = pathlib.Path('/home/.tmp/synthetic-browser-stderr')
dom = pathlib.Path('/home/.tmp/synthetic-browser-dom')
def launch(*args, **kwargs):
    if args and args[0][0] == '/usr/bin/chromium':
        if HEADLESS_PROBE:
            args=((*args[0][:-1],'--headless=new','--dump-dom',
                'data:text/html,<p>potbot-fixture-rendered</p>'),*args[1:])
            with dom.open('wb') as rendered, path.open('wb') as err:
                kwargs['stdout']=rendered
                kwargs['stderr']=err
                return original(*args, **kwargs)
        if PRIVATE_BUS:
            args=(('/usr/bin/dbus-run-session','--',*args[0]),*args[1:])
        with path.open('wb') as out:
            kwargs['stderr'] = out
            return original(*args, **kwargs)
    return original(*args, **kwargs)
worker.subprocess.Popen = launch
patterns = {
    'fixture_chromium_native_sandbox_unavailable': (
        b'No usable sandbox', b'Failed to move to new namespace', b'namespace sandbox'),
    'fixture_chromium_operation_denied': (b'Operation not permitted',),
    'fixture_chromium_root_uid': (b'Running as root',),
    'fixture_chromium_display_unavailable': (b'Missing X server', b'cannot open display'),
    'fixture_chromium_permission_denied': (b'Permission denied',),
    'fixture_chromium_zygote_error': (b'zygote_host_impl', b'zygote_communication'),
    'fixture_chromium_dbus_error': (b'Failed to connect to the bus',),
    'fixture_private_bus_start_error': (b'dbus-run-session:',b'Failed to start message bus'),
    'fixture_private_bus_bind_error': (b'Failed to bind socket',b'Failed to listen on socket'),
    'fixture_private_bus_readonly_error': (b'Read-only file system',),
    'fixture_private_bus_missing_path': (b'No such file or directory',),
    'fixture_chromium_shared_memory_error': (b'Failed to create shared memory',),
}
seen = set()
def report():
    if HEADLESS_PROBE and 'fixture_headless_rendered' not in seen:
        try:
            with dom.open('rb') as rendered:
                if b'<p>potbot-fixture-rendered</p>' in rendered.read(16384):
                    seen.add('fixture_headless_rendered')
                    print(json.dumps({'phase':'fixture_headless_rendered'}),flush=True)
        except OSError:
            pass
    try:
        with path.open('rb') as source:
            raw = source.read(65536)
    except OSError:
        return
    for phase, needles in patterns.items():
        if phase not in seen and any(needle in raw for needle in needles):
            seen.add(phase)
            print(json.dumps({'phase':phase}),flush=True)
def watch():
    for index in range(90):
        report()
        if index == 20 and not seen:
            print(json.dumps({'phase':'fixture_chromium_no_classified_error'}),flush=True)
        time.sleep(1)
threading.Thread(target=watch, daemon=True).start()
status = worker.main()
report()
raise SystemExit(status)
""".replace("PRIVATE_BUS", repr(args.private_session_bus)).replace(
                    "HEADLESS_PROBE", repr(args.headless_probe)
                ),
                encoding="utf8",
            )
        if args.sandbox_status_output is not None:
            # Only an internal diagnostic page in an empty synthetic fixture.
            # The production worker and owner UI never accept chrome:// URLs
            # through the sign-in envelope or expose any debugging interface.
            (code / "sandbox_status.py").write_text(
                """import subprocess, worker
original = subprocess.Popen
def launch(*args, **kwargs):
    if args and args[0][0]=='/usr/bin/chromium':
        flags=('--disable-gpu',) if SOFTWARE_RENDERING else ()
        args=((*args[0][:-1], *flags, 'chrome://sandbox/'),*args[1:])
    return original(*args, **kwargs)
worker.subprocess.Popen=launch
raise SystemExit(worker.main())
""".replace("SOFTWARE_RENDERING", repr(args.software_rendering)),
                encoding="utf8",
            )
        # Only synthetic static source is transferred into the test mount.
        env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(fixture),
            "DISPLAY": f":{display}",
            "XAUTHORITY": str(auth),
            "XDG_RUNTIME_DIR": str(runtime),
            "LANG": "C.UTF-8",
        }
        x_socket = Path(f"/tmp/.X11-unix/X{display}")
        xpra = None
        browser = None
        gateway_thread = None
        stop = threading.Event()
        gateway_path = fixture / "fixture.sock"
        group = None
        display_lease = None
        display_parent = None
        display_group_root = None
        gateway = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        gateway.bind(str(gateway_path))
        os.chmod(gateway_path, 0o600)
        gateway.listen(4)
        gateway.settimeout(0.25)

        def deny_gateway() -> None:
            while not stop.is_set():
                try:
                    peer, _ = gateway.accept()
                except TimeoutError:
                    continue
                except OSError:
                    return
                with peer:
                    peer.settimeout(1)
                    try:
                        peer.recv(4096)
                        peer.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
                    except OSError:
                        pass

        try:
            if args.fixture_cgroup:
                if os.geteuid() != 0:
                    raise RuntimeError("fixture cgroup needs root")
                candidate = Path("/sys/fs/cgroup") / ("potbot-owner-fixture-" + uuid4().hex)
                candidate.mkdir(mode=0o700)
                group = candidate
                for key, limit in {
                    "memory.max": 2 * 1024**3,
                    "memory.swap.max": 0,
                    "pids.max": 512,
                }.items():
                    (group / key).write_text(str(limit))
                    if int((group / key).read_text()) != limit:
                        raise RuntimeError("fixture cgroup limit failed")
                if (group / "cgroup.procs").read_text().strip():
                    raise RuntimeError("fixture group not empty")
            gateway_thread = threading.Thread(target=deny_gateway, daemon=True)
            gateway_thread.start()
            with (fixture / "xpra.log").open("wb") as log:
                if immutable:
                    from potbot.domain.auth import WorkspaceContext
                    from potbot.tools.native_owner_approvals import NativeOwnerScope
                    from potbot.tools.native_owner_cgroup import NativeOwnerCgroup
                    from potbot.tools.native_owner_display import NativeOwnerDisplayLease

                    suffix = uuid4().hex[:8]
                    display_root = Path("/run") / ("potbot-native-immutable-" + suffix)
                    display_root.mkdir(mode=0o700)
                    display_parent = Path("/sys/fs/cgroup") / ("potbot-native-immutable-" + suffix)
                    display_parent.mkdir(mode=0o700)
                    (display_parent / "cgroup.subtree_control").write_text("+memory +pids")
                    display_group_root = display_parent / "potbot-native-owner"
                    display_group_root.mkdir(mode=0o700)
                    (display_group_root / "cgroup.subtree_control").write_text("+memory +pids")
                    scope = NativeOwnerScope(
                        WorkspaceContext(uuid4(), uuid4()),
                        uuid4(),
                        uuid4(),
                        "a" * 64,
                        "fixture.example",
                        ("fixture.example",),
                    )
                    display_lease = NativeOwnerDisplayLease(
                        scope=scope,
                        operator_root=display_root,
                        xpra_sha256=args.fixture_xpra_sha256,
                        join_sha256=args.fixture_join_sha256,
                        resources=NativeOwnerCgroup(display_group_root),
                        still_approved=lambda: not stop.is_set(),
                    )
                    display_lease.start()
                    assert display_lease.healthy()
                    display, auth = display_lease.display, display_lease.authority
                    x_socket = Path(f"/tmp/.X11-unix/X{display}")
                    env.update(DISPLAY=f":{display}", XAUTHORITY=str(auth))
                elif args.xvfb_fixture:
                    # Fresh private cookie, never an existing display or host credential.
                    subprocess.run(
                        ["xauth", "-f", str(auth)],
                        input=(
                            f"add :{display} MIT-MAGIC-COOKIE-1 {secrets.token_hex(16)}\n"
                        ).encode(),
                        env=env,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5,
                        check=True,
                    )
                    if x_socket.exists() or Path(f"/tmp/.X{display}-lock").exists():
                        raise RuntimeError("fixture display already claimed")
                    xpra = subprocess.Popen(
                        [
                            "/usr/bin/Xvfb",
                            f":{display}",
                            "-screen",
                            "0",
                            "1280x800x24",
                            "-nolisten",
                            "tcp",
                            "-auth",
                            str(auth),
                            "-noreset",
                        ],
                        env=env,
                        cwd=fixture,
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=log,
                    )
                else:
                    xpra = subprocess.Popen(
                        [
                            "xpra",
                            "seamless",
                            f":{display}",
                            "--backend=x11",
                            "--use-display=no",
                            "--daemon=no",
                            "--attach=no",
                            "--exit-with-client=no",
                            "--start-new-commands=no",
                            "--systemd-run=no",
                            "--mdns=no",
                            "--readonly=yes",
                            "--clipboard=no",
                            "--printing=no",
                            "--file-transfer=no",
                            "--speaker=off",
                            "--microphone=off",
                            "--webcam=no",
                            "--html=off",
                            f"--socket-dir={sockets}",
                            f"--bind={sockets / 'protocol.sock'}",
                        ],
                        env=env,
                        cwd=fixture,
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=log,
                    )
                if not immutable:
                    for _ in range(80):
                        if xpra.poll() is not None:
                            raise RuntimeError("fixture display server exited")
                        if x_socket.is_socket() and auth.stat().st_size:
                            break
                        time.sleep(0.25)
                    else:
                        raise RuntimeError("fixture display server did not start")
                subprocess.run(
                    ["xdpyinfo"],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=5,
                )
                # Synchronize only the fixture's ephemeral authority with the
                # new UTS namespace, never existing Potbot/browser credentials.
                if not immutable:
                    result = subprocess.run(
                        ["xauth", "-f", str(auth), "nlist", f":{display}"],
                        env=env,
                        capture_output=True,
                        check=True,
                        timeout=5,
                    )
                    line = next(line for line in result.stdout.splitlines() if line.strip())
                    subprocess.run(
                        ["xauth", "-f", str(auth), "nmerge", "-"],
                        input=b"ffff" + line[4:] + b"\n",
                        env=env,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        check=True,
                        timeout=5,
                    )
                fd = _seccomp_fd(
                    private_owner_browser_ipc=True,
                    private_owner_chromium_nested=args.native_nesting,
                )
                try:
                    prefix = []
                    if group is not None:
                        prefix = [
                            "/usr/bin/python3",
                            "-c",
                            "import os,sys,pathlib;pathlib.Path(sys.argv[1]).write_text(str(os.getpid()));os.execv(sys.argv[2],sys.argv[2:])",
                            str(group / "cgroup.procs"),
                        ]
                    browser = subprocess.Popen(
                        [
                            *prefix,
                            "/usr/bin/bwrap",
                            "--unshare-all",
                            "--die-with-parent",
                            "--cap-drop",
                            "ALL",
                            "--uid",
                            "1000",
                            "--gid",
                            "1000",
                            "--ro-bind",
                            str(rootfs),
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
                            str(x_socket),
                            f"/home/.tmp/.X11-unix/X{display}",
                            "--ro-bind",
                            str(auth),
                            "/home/.tmp/potbot-agent-Xauthority",
                            "--dir",
                            "/home/.tmp/.potbot-connect",
                            "--ro-bind",
                            str(gateway_path),
                            "/home/.tmp/.potbot-connect/egress.sock",
                            *([] if immutable else ["--ro-bind", str(code), "/home/.tmp/.fixture"]),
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
                            "--chdir",
                            "/home/.tmp",
                            "--seccomp",
                            str(fd),
                            "--",
                            "/opt/potbot/browser/bin/python",
                            "/opt/potbot/native_owner_browser_worker.py"
                            if immutable
                            else "/home/.tmp/.fixture/diagnostic.py"
                            if args.diagnose_startup
                            else "/home/.tmp/.fixture/sandbox_status.py"
                            if args.sandbox_status_output is not None
                            else "/home/.tmp/.fixture/worker.py",
                        ],
                        pass_fds=(fd,),
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                    )
                finally:
                    os.close(fd)
                assert browser.stdin is not None
                browser.stdin.write(
                    (
                        json.dumps(
                            {
                                "mode": "owner-native-connect-v1",
                                "ownerOnly": True,
                                "sessionId": uuid4().hex,
                                "primaryHost": "fixture.example",
                                "hosts": ["fixture.example"],
                                "expiresUnix": time.time() + 120,
                                "parentNetDevice": host_device,
                                "parentNetInode": host_inode,
                                "gatewayToken": secrets.token_urlsafe(32),
                                "url": "https://fixture.example/",
                            }
                        )
                        + "\n"
                    ).encode()
                )
                browser.stdin.close()
                # Do not terminate just because a window appears: Chromium
                # can draw before the worker's separate startup receipt.
                window = False
                window_id = None
                assertion = {"native_browser_sandbox_verified": False}
                raw = bytearray()
                assert browser.stdout is not None
                receipt_line = b'{"phase":"native_browser_process_started"}\n'
                deadline = time.monotonic() + (
                    30 if args.diagnose_startup or args.sandbox_status_output else 75
                )
                while time.monotonic() < deadline:
                    ready, _, _ = select.select([browser.stdout.fileno()], [], [], 0)
                    if ready and len(raw) < 4096:
                        raw.extend(os.read(browser.stdout.fileno(), 4096 - len(raw)))
                    if browser.poll() is not None:
                        break
                    if not window:
                        listing = subprocess.run(
                            ["xwininfo", "-root", "-tree"],
                            env=env,
                            capture_output=True,
                            timeout=3,
                            check=False,
                        )
                        matched = re.search(
                            rb"(?m)^\s*(0x[0-9a-fA-F]+)\s+[^\n]*Chromium", listing.stdout
                        )
                        if matched:
                            window_id = int(matched.group(1), 16)
                            window = True
                    if (window or args.headless_probe) and receipt_line in raw:
                        assertion = fixture_sandbox_evidence(browser.pid, group)
                        if assertion["native_browser_sandbox_verified"]:
                            break
                    time.sleep(0.25)
                status_captured = False
                if (
                    args.sandbox_status_output is not None
                    and window_id is not None
                    and receipt_line in raw
                ):
                    # Xpra screenshots only this disposable, owner-less fixture
                    # display. Never run this against a private sign-in window.
                    screenshot = fixture / "sandbox-status.png"
                    time.sleep(1)
                    result = subprocess.run(
                        [
                            "/usr/bin/python3",
                            "-c",
                            (
                                "import gi,sys;"
                                "gi.require_version('Gdk','3.0');"
                                "gi.require_version('GdkX11','3.0');"
                                "from gi.repository import Gdk,GdkX11;"
                                "assert Gdk.init_check([])[0];"
                                "display=Gdk.Display.get_default();"
                                "window=GdkX11.X11Window.foreign_new_for_display(display,int(sys.argv[2]));"
                                "assert window is not None;"
                                "w,h=window.get_width(),window.get_height();"
                                "assert 0<w<=4096 and 0<h<=4096;"
                                "pix=Gdk.pixbuf_get_from_window(window,0,0,w,h);"
                                "assert pix is not None;"
                                "pix.savev(sys.argv[1],'png',[],[])"
                            ),
                            str(screenshot),
                            str(window_id),
                        ],
                        # Explicit disposable fixture Xauthority and DISPLAY;
                        # GDK reads the matched disposable Chromium window, not a live
                        # Xpra stream or application screenshot API.
                        env={**env, "GDK_BACKEND": "x11"},
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=10,
                        check=False,
                    )
                    if (
                        result.returncode == 0
                        and screenshot.is_file()
                        and screenshot.stat().st_size <= 8 * 1024 * 1024
                    ):
                        data = screenshot.read_bytes()
                        if data.startswith(b"\x89PNG\r\n\x1a\n"):
                            with args.sandbox_status_output.open("xb") as out:
                                out.write(data)
                            status_captured = True
                intentional_stop = browser.poll() is None
                if intentional_stop:
                    terminate(browser)
                raw.extend(browser.stdout.read(max(0, 4096 - len(raw))))
                # Only fixed worker phase rows are retained. No arbitrary
                # browser process output is ever published.
                phases = []
                for line in raw.splitlines():
                    try:
                        value = json.loads(line)
                        if set(value) == {"phase"} and value["phase"] in {
                            "native_browser_process_started",
                            "native_browser_process_closed",
                            "native_browser_launch_rejected",
                            "fixture_chromium_native_sandbox_unavailable",
                            "fixture_chromium_operation_denied",
                            "fixture_chromium_root_uid",
                            "fixture_chromium_display_unavailable",
                            "fixture_chromium_permission_denied",
                            "fixture_chromium_other_exit",
                            "fixture_chromium_zygote_error",
                            "fixture_chromium_dbus_error",
                            "fixture_private_bus_start_error",
                            "fixture_private_bus_bind_error",
                            "fixture_private_bus_readonly_error",
                            "fixture_private_bus_missing_path",
                            "fixture_chromium_shared_memory_error",
                            "fixture_chromium_no_classified_error",
                            "fixture_headless_rendered",
                        }:
                            phases.append(value["phase"])
                    except (TypeError, ValueError):
                        continue
                print(
                    json.dumps(
                        {
                            "immutable_worker_executed": immutable,
                            "exclusive_native_display": display_lease is not None
                            and display_lease.healthy(),
                            "xpra_sha256": args.fixture_xpra_sha256,
                            "join_sha256": args.fixture_join_sha256,
                            "worker_sha256": args.immutable_worker_sha256,
                            "fixture_overlay_used": not immutable,
                            "fixture_xpra": not args.xvfb_fixture,
                            "fixture_xvfb": args.xvfb_fixture,
                            "diagnostic_only": args.diagnose_startup,
                            "private_session_bus_fixture_only": args.private_session_bus,
                            "headless_probe_fixture_only": args.headless_probe,
                            "software_rendering_fixture_only": args.software_rendering,
                            "sandbox_status_fixture_only": args.sandbox_status_output is not None,
                            "sandbox_status_captured": status_captured,
                            "native_nesting": args.native_nesting,
                            "native_process_started": "native_browser_process_started" in phases,
                            "native_window_observed": window,
                            **assertion,
                            "fixture_intentional_stop": intentional_stop,
                            "worker_phases": phases,
                            "worker_exit_status": browser.returncode,
                            "external_requests": 0,
                            "oauth_qualified": False,
                        },
                        sort_keys=True,
                    )
                )
                return (
                    0
                    if window
                    and "native_browser_process_started" in phases
                    and assertion["native_browser_sandbox_verified"]
                    and not args.diagnose_startup
                    and args.sandbox_status_output is None
                    else 1
                )
        finally:
            # Independently attempt each retirement. A transient browser-leaf
            # EBUSY must not skip the private display or gateway fence.
            failures = []
            try:
                terminate(browser)
            except (OSError, subprocess.SubprocessError):
                failures.append("browser_process")
            browser_retired = group is None
            if group is not None:
                try:
                    browser_retired = retire_fixture_cgroup(group)
                except (OSError, ValueError):
                    browser_retired = False
                if not browser_retired:
                    failures.append("browser_cgroup")
            stop.set()
            try:
                terminate(xpra)
            except (OSError, subprocess.SubprocessError):
                failures.append("legacy_display")
            if display_lease is not None:
                retired = display_lease.retire()
                if retired and display_group_root is not None and display_parent is not None:
                    try:
                        display_group_root.rmdir()
                        display_parent.rmdir()
                    except OSError:
                        retired = False
                if not retired:
                    failures.append("exclusive_display")
                print(
                    json.dumps(
                        {
                            "exclusive_native_display_retired": retired,
                            "exclusive_display_failure_phase": display_lease.failure_phase,
                            "display_cgroup_root_removed": display_parent is not None
                            and not display_parent.exists(),
                        }
                    ),
                    flush=True,
                )
            gateway.close()
            if gateway_thread is not None:
                gateway_thread.join(timeout=3)
                if gateway_thread.is_alive():
                    failures.append("gateway_thread")
            print(
                json.dumps(
                    {
                        "browser_fixture_cgroup_retired": browser_retired,
                        "fixture_cleanup_failures": failures,
                    }
                ),
                flush=True,
            )
            if failures:
                raise RuntimeError("Synthetic fixture retirement incomplete")


if __name__ == "__main__":
    raise SystemExit(main())
