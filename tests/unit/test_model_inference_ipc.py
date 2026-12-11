from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from potbot.domain.errors import CapabilityUnavailableError
from potbot.tools.isolation import _seccomp_fd


def test_inference_ipc_is_an_explicit_exclusive_profile():
    with pytest.raises(CapabilityUnavailableError, match="must not be combined"):
        _seccomp_fd(private_model_ipc=True, private_syn_unix=True)


@pytest.mark.skipif(
    os.name != "posix" or not Path("/usr/bin/bwrap").exists(),
    reason="requires native Linux isolation",
)
def test_native_inference_ipc_has_no_external_network():
    code = r"""
import ctypes,errno,json,os,socket
from pathlib import Path
result={}
for family,kind,label in [(socket.AF_INET,socket.SOCK_DGRAM,'udp'),(socket.AF_PACKET,socket.SOCK_RAW,'raw')]:
 try:socket.socket(family,kind);result[label]=False
 except OSError as e:result[label]=e.errno==errno.EPERM
a,b=socket.socketpair();a.sendall(b'ok');result['unix']=b.recv(2)==b'ok';a.close();b.close()
s=socket.socket();s.bind(('127.0.0.1',0));s.listen(1);c=socket.socket();c.connect(s.getsockname());peer,_=s.accept();c.sendall(b'ok');result['tcp']=peer.recv(2)==b'ok';peer.close();c.close();s.close()
result['no_route']=not Path('/proc/net/route').read_text().splitlines()[1:]
interfaces=[line.split(':')[0].strip() for line in Path('/proc/net/dev').read_text().splitlines()[2:]]
result['only_loopback']=interfaces==['lo']
libc=ctypes.CDLL(None,use_errno=True);head=ctypes.c_void_p();status=libc.getifaddrs(ctypes.byref(head));result['interface_enumeration']=status==0
if status==0:libc.freeifaddrs(head)
try:socket.socket(socket.AF_NETLINK,socket.SOCK_RAW,16);result['other_netlink_denied']=False
except OSError as error:result['other_netlink_denied']=error.errno==errno.EPERM
result['namespace']=os.readlink('/proc/self/ns/net')
print(json.dumps(result))
"""
    descriptor = _seccomp_fd(private_model_ipc=True)
    try:
        process = subprocess.run(
            [
                "/usr/bin/bwrap",
                "--unshare-all",
                "--die-with-parent",
                "--new-session",
                "--cap-drop",
                "ALL",
                "--ro-bind",
                "/usr",
                "/usr",
                "--symlink",
                "usr/bin",
                "/bin",
                "--symlink",
                "usr/lib",
                "/lib",
                "--symlink",
                "usr/lib64",
                "/lib64",
                "--proc",
                "/proc",
                "--dev",
                "/dev",
                "--tmpfs",
                "/tmp",
                "--seccomp",
                str(descriptor),
                "--",
                "/usr/bin/python3",
                "-I",
                "-B",
                "-c",
                code,
            ],
            pass_fds=(descriptor,),
            capture_output=True,
            timeout=20,
            check=False,
        )
    finally:
        os.close(descriptor)
    assert process.returncode == 0, process.stderr.decode(errors="replace")
    result = json.loads(process.stdout)
    assert result.pop("namespace") != os.readlink("/proc/self/ns/net")
    assert all(result.values()), result
