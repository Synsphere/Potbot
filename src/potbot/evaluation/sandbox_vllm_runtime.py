"""Offline vLLM benchmark service with private engine IPC and Unix client IPC."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, BinaryIO

from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError
from potbot.evaluation.sandbox_llama_runtime import _UnixConnection
from potbot.tools.isolation import _seccomp_fd
from potbot.tools.sandbox_environment import launcher_environment


class SandboxVllmServer:
    """The API socket is the only shared IPC path; no host TCP route is exposed.

    vLLM's engine requires TCP rendezvous and Unix IPC inside its own namespace.
    The explicit seccomp profile denies raw IP/packet and Internet datagram sockets and namespace
    escapes. A native probe checks the namespace, routes, mounts and CUDA first.
    """

    def __init__(
        self,
        *,
        runtime: Path,
        bulk_packages: Path,
        checkpoint: Path,
        ipc: Path,
        cache: Path,
        log: Path,
        alias: str,
        context_tokens: int = 8192,
        gpu_fraction: float = 0.78,
        structured_output_backend: str | None = None,
    ) -> None:
        for path in (runtime, bulk_packages, checkpoint, ipc, cache, log.parent):
            if not path.is_absolute() or path.is_symlink() or path.resolve() != path:
                raise InvalidInputError("vLLM benchmark paths must be canonical")
        if not (runtime / "vllm").is_dir() or not (checkpoint / "config.json").is_file():
            raise InvalidInputError("Installed vLLM runtime or checkpoint is incomplete")
        if not 512 <= context_tokens <= 32768 or not 0.2 <= gpu_fraction <= 0.9:
            raise InvalidInputError("vLLM context or GPU allocation is outside its bound")
        if not alias or len(alias) > 100 or "/" in alias:
            raise InvalidInputError("Use a bounded local served alias")
        if structured_output_backend not in {None, "auto", "xgrammar", "guidance"}:
            raise InvalidInputError("Choose a supported native structured-output backend")
        self.structured_output_backend = structured_output_backend
        self.runtime, self.bulk_packages, self.checkpoint = runtime, bulk_packages, checkpoint
        self.ipc, self.cache, self.log, self.alias = ipc, cache, log, alias
        self.context_tokens, self.gpu_fraction = context_tokens, gpu_fraction
        self.socket_path = ipc / "vllm.sock"
        self.process: subprocess.Popen[bytes] | None = None
        self.log_stream: BinaryIO | None = None
        ipc.mkdir(mode=0o700, parents=True, exist_ok=True)
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.socket_path.exists():
            raise InvalidInputError("Existing vLLM socket has unresolved ownership")

    def _launch(self, command: list[str]) -> tuple[list[str], int]:
        descriptor = _seccomp_fd(private_model_ipc=True)
        args = [
            "/usr/bin/bwrap",
            "--unshare-all",
            "--clearenv",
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
            "--dir",
            "/dev/shm",
            "--tmpfs",
            "/dev/shm",
            "--dev-bind",
            "/dev/dxg",
            "/dev/dxg",
            "--tmpfs",
            "/tmp",
            "--ro-bind",
            str(self.runtime),
            "/runtime",
            "--ro-bind",
            str(self.bulk_packages),
            str(self.bulk_packages),
            "--ro-bind",
            str(self.checkpoint),
            "/checkpoint",
            "--bind",
            str(self.ipc),
            "/ipc",
            "--bind",
            str(self.cache),
            "/cache",
            "--chdir",
            "/tmp",
            "--seccomp",
            str(descriptor),
        ]
        environment = {
            "PATH": "/runtime/ninja/data/bin:/usr/local/bin:/usr/bin:/bin",
            "PYTHONPATH": "/runtime/nvidia_cutlass_dsl/dsl_packages:/runtime",
            "LD_LIBRARY_PATH": "/usr/lib/wsl/lib",
            "TRITON_LIBCUDA_PATH": "/usr/lib/wsl/lib",
            "HOME": "/tmp",
            "TMPDIR": "/tmp",
            "LC_ALL": "C.UTF-8",
            "HF_HOME": "/cache/huggingface",
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
            "VLLM_CACHE_ROOT": "/cache/vllm",
            "XDG_CACHE_HOME": "/cache/xdg",
            "TRITON_CACHE_DIR": "/cache/triton",
            "TORCHINDUCTOR_CACHE_DIR": "/cache/inductor",
            "CUDA_CACHE_PATH": "/cache/cuda",
            "VLLM_NO_USAGE_STATS": "1",
            "DO_NOT_TRACK": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "VLLM_HOST_IP": "127.0.0.1",
            "GLOO_SOCKET_IFNAME": "lo",
            "NCCL_SOCKET_IFNAME": "lo",
            "VLLM_RPC_BASE_PATH": "/tmp",
            "TOKENIZERS_PARALLELISM": "false",
            "OMP_NUM_THREADS": "8",
        }
        for key, value in environment.items():
            args.extend(("--setenv", key, value))
        return [*args, "--", *command], descriptor

    def qualify(self) -> dict[str, Any]:
        code = r"""
import ctypes,errno,json,os,socket
from pathlib import Path
r={'private_home':not Path('/home').exists() and not Path('/root').exists(),'cuda_device':Path('/dev/dxg').is_char_device(),'net_namespace':os.readlink('/proc/self/ns/net'),'mount_namespace':os.readlink('/proc/self/ns/mnt')}
for key in ('Seccomp','NoNewPrivs','CapEff'):r[key]=next(s.split(':',1)[1].strip() for s in Path('/proc/self/status').read_text().splitlines() if s.startswith(key+':'))
r['no_external_ipv4_route']=not Path('/proc/net/route').read_text().splitlines()[1:]
r['only_loopback']=[line.split(':')[0].strip() for line in Path('/proc/net/dev').read_text().splitlines()[2:]]==['lo']
libc=ctypes.CDLL(None,use_errno=True);head=ctypes.c_void_p();status=libc.getifaddrs(ctypes.byref(head));r['interfaces_enumerable']=status==0
if status==0:libc.freeifaddrs(head)
try:socket.socket(socket.AF_NETLINK,socket.SOCK_RAW,16);r['other_netlink_denied']=False
except OSError as error:r['other_netlink_denied']=error.errno==errno.EPERM
try:
 s=socket.socket(socket.AF_INET,socket.SOCK_STREAM);s.settimeout(1);s.connect(('203.0.113.1',443));s.close();r['external_connect_denied']=False
except OSError:r['external_connect_denied']=True
s=socket.socket();s.bind(('127.0.0.1',0));s.listen(1);c=socket.socket();c.connect(s.getsockname());peer,_=s.accept();c.sendall(b'ok');r['private_tcp_works']=peer.recv(2)==b'ok';peer.close();c.close();s.close()
a,b=socket.socketpair();a.sendall(b'ok');r['private_unix_works']=b.recv(2)==b'ok';a.close();b.close()
try:socket.socket(socket.AF_INET,socket.SOCK_DGRAM);r['datagram_denied']=False
except OSError as e:r['datagram_denied']=e.errno==errno.EPERM
for key,path in [('checkpoint_readonly','/checkpoint/config.json'),('runtime_readonly','/runtime/denied-write')]:
 try:f=os.open(path,os.O_WRONLY|os.O_CREAT,0o600);os.close(f);r[key]=False
 except OSError as e:r[key]=e.errno in (errno.EROFS,errno.EACCES,errno.EPERM)
cuda=ctypes.CDLL('libcuda.so.1');r['cuda_init']=cuda.cuInit(0)
print(json.dumps(r))
"""
        args, descriptor = self._launch(["/usr/local/bin/python3.12", "-I", "-B", "-c", code])
        try:
            result = subprocess.run(
                args,
                pass_fds=(descriptor,),
                capture_output=True,
                timeout=30,
                env=launcher_environment(),
                check=False,
            )
        finally:
            os.close(descriptor)
        if result.returncode:
            raise CapabilityUnavailableError(
                "vLLM native boundary probe failed: "
                + result.stderr.decode(errors="replace")[-2000:]
            )
        record: dict[str, Any] = json.loads(result.stdout)
        record["host_net_namespace"] = os.readlink("/proc/self/ns/net")
        record["host_mount_namespace"] = os.readlink("/proc/self/ns/mnt")
        record["passed"] = (
            all(
                record[key]
                for key in (
                    "private_home",
                    "cuda_device",
                    "no_external_ipv4_route",
                    "only_loopback",
                    "interfaces_enumerable",
                    "other_netlink_denied",
                    "external_connect_denied",
                    "private_tcp_works",
                    "private_unix_works",
                    "datagram_denied",
                    "checkpoint_readonly",
                    "runtime_readonly",
                )
            )
            and record["cuda_init"] == 0
            and record["Seccomp"] == "2"
            and record["NoNewPrivs"] == "1"
            and int(record["CapEff"], 16) == 0
            and record["net_namespace"] != record["host_net_namespace"]
            and record["mount_namespace"] != record["host_mount_namespace"]
        )
        if not record["passed"]:
            raise CapabilityUnavailableError("vLLM boundary did not qualify: " + json.dumps(record))
        return record

    def start(self, *, timeout: float = 600) -> dict[str, Any]:
        args, descriptor = self._launch(
            [
                "/usr/local/bin/python3.12",
                "-B",
                "-m",
                "vllm.entrypoints.cli.main",
                "serve",
                "/checkpoint",
                "--uds",
                "/ipc/vllm.sock",
                "--served-model-name",
                self.alias,
                "--max-model-len",
                str(self.context_tokens),
                "--max-num-batched-tokens",
                "2048",
                "--max-num-seqs",
                "1",
                "--enforce-eager",
                "--gpu-memory-utilization",
                str(self.gpu_fraction),
                "--load-format",
                "safetensors",
                "--safetensors-load-strategy",
                "eager",
                "--cpu-offload-gb",
                "0",
                *(
                    ["--structured-outputs-config.backend", self.structured_output_backend]
                    if self.structured_output_backend is not None
                    else []
                ),
            ]
        )
        self.log_stream = self.log.open("xb")
        started = time.monotonic()
        try:
            process = subprocess.Popen(
                args,
                pass_fds=(descriptor,),
                stdin=subprocess.DEVNULL,
                stdout=self.log_stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=launcher_environment(),
            )
        finally:
            os.close(descriptor)
        self.process = process
        while time.monotonic() - started < timeout:
            if process.poll() is not None:
                raise CapabilityUnavailableError(
                    f"Sandbox vLLM exited {process.returncode}; see retained log"
                )
            try:
                result = self.request("GET", "/v1/models", timeout=2)
                if self.alias in [row["id"] for row in result.get("data", [])]:
                    return {
                        "pid": process.pid,
                        "ready_seconds": round(time.monotonic() - started, 3),
                        "argv": args,
                        "models": result,
                        "context_tokens": self.context_tokens,
                        "gpu_fraction": self.gpu_fraction,
                        "structured_output_backend": self.structured_output_backend or "auto",
                    }
            except (OSError, TimeoutError):
                pass
            time.sleep(0.5)
        raise CapabilityUnavailableError("Sandbox vLLM exceeded its startup deadline")

    def request(
        self, method: str, path: str, payload: dict[str, Any] | None = None, *, timeout: float = 90
    ) -> dict[str, Any]:
        connection = _UnixConnection(self.socket_path, timeout)
        try:
            connection.request(
                method,
                path,
                body=None if payload is None else json.dumps(payload, allow_nan=False).encode(),
                headers={"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            raw = response.read(131073)
            if response.status != 200 or len(raw) > 131072:
                raise CapabilityUnavailableError(
                    f"Sandbox vLLM HTTP {response.status}: " + raw[-500:].decode(errors="replace")
                )
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise CapabilityUnavailableError("Sandbox vLLM returned a non-object")
            return result
        finally:
            connection.close()

    def close(self) -> dict[str, Any]:
        if self.process is None:
            return {"started": False, "exit_verified": True}
        if self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGTERM)
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait(timeout=10)
        if self.log_stream:
            self.log_stream.close()
        if self.socket_path.exists():
            self.socket_path.unlink()
        return {
            "started": True,
            "pid": self.process.pid,
            "exit_code": self.process.returncode,
            "exit_verified": self.process.poll() is not None,
            "socket_removed": not self.socket_path.exists(),
        }
