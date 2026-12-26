#!/usr/bin/env python3
"""Qualify the distinct owner-browser socket seccomp profile in Linux netns.

Developer-only, no real browser/account or outside network traffic.
"""

from __future__ import annotations

import argparse
import ctypes
import errno
import json
import os
import platform
import socket
import subprocess
import sys

from potbot.tools.isolation import _seccomp_fd
from potbot.tools.native_owner_browser import network_namespace_identity, verify_private_namespace


class SockFilter(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_ushort),
        ("jt", ctypes.c_ubyte),
        ("jf", ctypes.c_ubyte),
        ("k", ctypes.c_uint32),
    ]


class SockProg(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(SockFilter))]


def apply_filter(owner: bool, nested: bool) -> None:
    fd = _seccomp_fd(
        private_owner_browser_ipc=owner,
        private_browser_unix=not owner,
        private_owner_chromium_nested=nested,
    )
    try:
        raw = os.read(fd, 32768)
    finally:
        os.close(fd)
    size = ctypes.sizeof(SockFilter)
    assert 0 < len(raw) < 32768 and len(raw) % size == 0
    filters = (SockFilter * (len(raw) // size)).from_buffer_copy(raw)
    program = SockProg(len(filters), ctypes.cast(filters, ctypes.POINTER(SockFilter)))
    libc = ctypes.CDLL(None, use_errno=True)
    assert libc.prctl(38, 1, 0, 0, 0) == 0  # PR_SET_NO_NEW_PRIVS
    assert libc.prctl(22, 2, ctypes.byref(program), 0, 0) == 0  # SECCOMP_MODE_FILTER


def denied(family: int, kind: int, proto: int = 0) -> None:
    try:
        with socket.socket(family, kind, proto):
            pass
    except OSError as error:
        assert error.errno == errno.EPERM, error.errno
    else:
        raise AssertionError("forbidden socket was admitted")


def check_nested_namespace_creation(libc: ctypes.CDLL) -> None:
    # Chromium uses clone(NEWUSER|NEWPID|NEWNET), then its own
    # unprivileged user-namespace probe. Exercise only disposable child
    # namespaces, not the host or the live browser. A kernel that does
    # not support these operations fails this qualification.
    child = os.fork()
    if child == 0:
        before = os.stat("/proc/self/ns/user").st_ino
        result = libc.unshare(0x10000000)
        os._exit(0 if result == 0 and os.stat("/proc/self/ns/user").st_ino != before else 1)
    _, status = os.waitpid(child, 0)
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0, "nested userns unavailable"
    syscall = {"x86_64": 56, "aarch64": 220}.get(platform.machine().lower())
    assert syscall is not None, "unqualified clone ABI"
    libc.syscall.restype = ctypes.c_long
    pid = libc.syscall(syscall, ctypes.c_ulong(0x70000000 | 17), 0, 0, 0, 0)
    if pid == 0:
        os._exit(0)
    assert pid > 0, "nested user/PID/network namespace clone unavailable"
    _, status = os.waitpid(pid, 0)
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
    # Reject mount namespace creation even under the experimental profile.
    denied_pid = libc.syscall(syscall, ctypes.c_ulong(0x00020000 | 17), 0, 0, 0, 0)
    if denied_pid == 0:
        os._exit(1)
    if denied_pid > 0:
        os.waitpid(denied_pid, 0)
        raise AssertionError("mount namespace clone unexpectedly allowed")
    assert ctypes.get_errno() == errno.EPERM


def inside(owner: bool, host: tuple[int, int], *, nested: bool = False) -> None:
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True, timeout=10)
    verify_private_namespace(host)
    apply_filter(owner, nested)
    pair = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    for channel in pair:
        channel.close()
    if owner:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
                client.connect(listener.getsockname())
                connection, _ = listener.accept()
                with connection:
                    client.sendall(b"local")
                    assert connection.recv(5) == b"local"
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM):
            pass
    else:
        denied(socket.AF_INET, socket.SOCK_STREAM)
    denied(socket.AF_INET, socket.SOCK_DGRAM)
    denied(socket.AF_INET6, socket.SOCK_DGRAM)
    denied(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
    denied(socket.AF_PACKET, socket.SOCK_RAW)
    libc = ctypes.CDLL(None, use_errno=True)
    assert libc.unshare(0) == -1 and ctypes.get_errno() == errno.EPERM
    assert libc.setns(-1, 0) == -1 and ctypes.get_errno() == errno.EPERM
    assert libc.unshare(0x00020000) == -1 and ctypes.get_errno() == errno.EPERM
    assert libc.unshare(0x40000000) == -1 and ctypes.get_errno() == errno.EPERM
    assert libc.mount(None, None, None, 0, None) == -1 and ctypes.get_errno() == errno.EPERM
    if nested:
        check_nested_namespace_creation(libc)
    else:
        assert libc.unshare(0x10000000) == -1 and ctypes.get_errno() == errno.EPERM
    print(
        json.dumps(
            {
                "profile": "native-owner-nested"
                if nested
                else "native-owner"
                if owner
                else "existing-controlled",
                "isolated_netns": True,
                "tcp_loopback": owner,
                "unix_ipc": True,
                "udp_raw_packet_denied": True,
                "namespace_syscalls_denied": not nested,
                "namespace_join_and_mount_denied": True,
                "nested_chromium_creation_verified": nested,
                "external_requests": 0,
            },
            sort_keys=True,
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--inside", choices=("owner", "existing", "nested"))
    parser.add_argument("--host-device", type=int)
    parser.add_argument("--host-inode", type=int)
    args = parser.parse_args()
    if args.inside:
        assert args.host_device is not None and args.host_inode is not None
        inside(
            args.inside != "existing",
            (args.host_device, args.host_inode),
            nested=args.inside == "nested",
        )
        return
    device, inode = network_namespace_identity()
    for profile in ("owner", "existing", "nested"):
        subprocess.run(
            [
                "unshare",
                "--net",
                "--fork",
                sys.executable,
                __file__,
                "--inside",
                profile,
                "--host-device",
                str(device),
                "--host-inode",
                str(inode),
            ],
            check=True,
            timeout=30,
        )


if __name__ == "__main__":
    main()
