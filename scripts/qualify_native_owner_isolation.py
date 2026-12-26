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


def apply_filter(owner: bool) -> None:
    fd = _seccomp_fd(private_owner_browser_ipc=owner, private_browser_unix=not owner)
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


def inside(owner: bool, host: tuple[int, int]) -> None:
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True, timeout=10)
    verify_private_namespace(host)
    apply_filter(owner)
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
    print(
        json.dumps(
            {
                "profile": "native-owner" if owner else "existing-controlled",
                "isolated_netns": True,
                "tcp_loopback": owner,
                "unix_ipc": True,
                "udp_raw_packet_denied": True,
                "namespace_syscalls_denied": True,
                "external_requests": 0,
            },
            sort_keys=True,
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--inside", choices=("owner", "existing"))
    parser.add_argument("--host-device", type=int)
    parser.add_argument("--host-inode", type=int)
    args = parser.parse_args()
    if args.inside:
        assert args.host_device is not None and args.host_inode is not None
        inside(args.inside == "owner", (args.host_device, args.host_inode))
        return
    device, inode = network_namespace_identity()
    for profile in ("owner", "existing"):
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
