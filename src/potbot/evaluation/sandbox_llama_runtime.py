"""Explicit local benchmark llama.cpp server inside Potbot's Linux isolation.

This is a standalone benchmark adapter, not admission to a production workspace.
The caller selects verified runtime/model files and owns every child until exit.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import time
from dataclasses import dataclass
from http.client import HTTPConnection
from pathlib import Path
from typing import Any

from potbot.domain.errors import CapabilityUnavailableError, InvalidInputError
from potbot.evaluation.llama_benchmark_cache_policy import BenchmarkCachePolicy, CacheLogGuard
from potbot.evaluation.specialist_lora import SpecialistLora
from potbot.tools.isolation import _seccomp_fd
from potbot.tools.sandbox_environment import launcher_environment


@dataclass(frozen=True)
class LlamaSandboxSettings:
    context_tokens: int = 4096
    output_tokens: int = 384
    threads: int = 8
    gpu_layers: str = "auto"
    fit_target_mib: int = 768
    flash_attention: str = "on"
    seed: int = 42
    cuda_graphs: bool = True
    cpu_moe: bool = False
    cpu_moe_layers: int | None = None
    repack_weights: bool = True
    load_mode: str = "auto"

    def __post_init__(self) -> None:
        if (
            type(self.cuda_graphs) is not bool
            or type(self.cpu_moe) is not bool
            or type(self.repack_weights) is not bool
            or self.load_mode not in {"auto", "mmap"}
            or self.cpu_moe_layers is not None
            and (type(self.cpu_moe_layers) is not int or not 0 <= self.cpu_moe_layers <= 256)
            or self.cpu_moe
            and self.cpu_moe_layers is not None
            or not 512 <= self.context_tokens <= 32768
            or not 16 <= self.output_tokens < self.context_tokens
            or not 1 <= self.threads <= 64
            or self.gpu_layers not in {"auto", "all", *map(str, range(257))}
            or not 256 <= self.fit_target_mib <= 4096
            or self.flash_attention not in {"on", "off", "auto"}
            or not 0 <= self.seed < 2**32
        ):
            raise InvalidInputError("Invalid bounded sandbox inference settings")


class _UnixConnection(HTTPConnection):
    def __init__(self, path: Path, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


class SandboxLlamaServer:
    """One pinned model, read-only runtime, AF_UNIX IPC and explicit CUDA device."""

    def __init__(
        self,
        *,
        runtime: Path,
        executable: Path,
        model: Path,
        ipc: Path,
        log: Path,
        alias: str,
        settings: LlamaSandboxSettings,
        adapter: SpecialistLora | None = None,
        benchmark_cache_policy: object = None,
    ) -> None:
        if os.name != "posix" or not Path("/dev/dxg").is_char_device():
            raise CapabilityUnavailableError("This benchmark requires the WSL CUDA device")
        for path in (runtime, executable, model, ipc, log.parent):
            if not path.is_absolute() or path.is_symlink() or path.resolve() != path:
                raise InvalidInputError("Sandbox runtime paths must be canonical and explicit")
        if (
            not executable.is_relative_to(runtime)
            or not executable.is_file()
            or not model.is_file()
        ):
            raise InvalidInputError("Sandbox runtime/model inputs are incomplete")
        if any(ipc.is_relative_to(path) or path.is_relative_to(ipc) for path in (runtime, model)):
            raise InvalidInputError("Writable IPC and read-only inputs must be disjoint")
        if not alias or len(alias) > 100 or any(v in alias for v in ("/", "\0", "\n")):
            raise InvalidInputError("Invalid model alias")
        if adapter is not None:
            if ipc.is_relative_to(adapter.path) or adapter.path.is_relative_to(ipc):
                raise InvalidInputError("Writable IPC and specialist adapter must be disjoint")
            adapter.verify_file(model)
        self.adapter = adapter
        try:
            self.benchmark_cache_policy = BenchmarkCachePolicy.parse(benchmark_cache_policy)
        except ValueError as error:
            raise InvalidInputError(str(error)) from error
        self._cache_guard: CacheLogGuard | None = None
        ipc.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.runtime, self.executable, self.model = runtime, executable, model
        self.ipc, self.log, self.alias, self.settings = ipc, log, alias, settings
        self.socket_path = ipc / "llama.sock"
        if self.socket_path.exists():
            raise InvalidInputError("Existing server socket has unresolved custody")
        self.process: subprocess.Popen[bytes] | None = None
        self._log_stream: Any = None

    def _launch(self, command: list[str]) -> tuple[list[str], int]:
        descriptor = _seccomp_fd(private_syn_unix=True)
        libraries = {
            str(path.parent.relative_to(self.runtime))
            for path in self.runtime.glob("**/libggml*.so*")
        }
        libraries.update(
            str(path.parent.relative_to(self.runtime))
            for path in self.runtime.glob("**/libcudart*.so*")
        )
        environment = {
            "PATH": "/usr/bin:/bin",
            "HOME": "/tmp",
            "TMPDIR": "/tmp",
            "XDG_CACHE_HOME": "/tmp/cache",
            "CUDA_CACHE_PATH": "/tmp/cuda-cache",
            "LD_LIBRARY_PATH": ":".join("/runtime/" + name for name in sorted(libraries))
            + ":/usr/lib/wsl/lib",
            "HF_HUB_OFFLINE": "1",
            "LC_ALL": "C.UTF-8",
        }
        if not self.settings.cuda_graphs:
            environment["GGML_CUDA_DISABLE_GRAPHS"] = "1"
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
            "--dev-bind",
            "/dev/dxg",
            "/dev/dxg",
            "--tmpfs",
            "/tmp",
            "--dir",
            "/models",
            "--ro-bind",
            str(self.model),
            "/models/model.gguf",
            "--ro-bind",
            str(self.runtime),
            "/runtime",
            "--bind",
            str(self.ipc),
            "/ipc",
            "--chdir",
            "/tmp",
            "--seccomp",
            str(descriptor),
        ]
        if self.adapter is not None:
            args.extend(("--ro-bind", str(self.adapter.path), "/models/adapter.gguf"))
        for key, value in environment.items():
            args.extend(("--setenv", key, value))
        args.extend(("--", *command))
        return args, descriptor

    def qualify(self) -> dict[str, Any]:
        probe = r"""
import ctypes,errno,json,os,socket
from pathlib import Path
result={'uid':os.getuid(),'gid':os.getgid(),'net_namespace':os.readlink('/proc/self/ns/net'),'mount_namespace':os.readlink('/proc/self/ns/mnt'),'private_host_home_absent':not Path('/home').exists() and not Path('/root').exists(),'cuda_device':Path('/dev/dxg').is_char_device()}
for name in ('Seccomp','CapEff','NoNewPrivs'):
    result[name]=next(line.split(':',1)[1].strip() for line in Path('/proc/self/status').read_text().splitlines() if line.startswith(name+':'))
denied=[]
for family in (socket.AF_INET,socket.AF_INET6):
    try:
        channel=socket.socket(family,socket.SOCK_STREAM);channel.close();denied.append(False)
    except OSError as error: denied.append(error.errno in (errno.EPERM,errno.EACCES))
result['internet_sockets_denied']=all(denied)
for name,path in (('model_readonly','/models/model.gguf'),('runtime_readonly','/runtime/denied-write-probe')):
    try:
        descriptor=os.open(path,os.O_WRONLY|os.O_CREAT,0o600);os.close(descriptor);result[name]=False
    except OSError as error: result[name]=error.errno in (errno.EROFS,errno.EACCES,errno.EPERM)
if Path('/models/adapter.gguf').exists():
    try:
        descriptor=os.open('/models/adapter.gguf',os.O_WRONLY);os.close(descriptor);result['adapter_readonly']=False
    except OSError as error: result['adapter_readonly']=error.errno in (errno.EROFS,errno.EACCES,errno.EPERM)
cuda=ctypes.CDLL('libcuda.so.1');result['cuda_init']=cuda.cuInit(0);count=ctypes.c_int();result['cuda_count_status']=cuda.cuDeviceGetCount(ctypes.byref(count));result['cuda_devices']=count.value
print(json.dumps(result))
"""
        args, descriptor = self._launch(["/usr/bin/python3", "-c", probe])
        try:
            completed = subprocess.run(
                args,
                pass_fds=(descriptor,),
                capture_output=True,
                timeout=30,
                check=False,
                env=launcher_environment(),
            )
        finally:
            os.close(descriptor)
        if completed.returncode:
            raise CapabilityUnavailableError(
                "Native CUDA isolation probe failed: "
                + completed.stderr.decode(errors="replace")[-2000:]
            )
        result: dict[str, Any] = json.loads(completed.stdout)
        result["host_net_namespace"] = os.readlink("/proc/self/ns/net")
        result["host_mount_namespace"] = os.readlink("/proc/self/ns/mnt")
        result["passed"] = (
            all(
                result[key]
                for key in (
                    "private_host_home_absent",
                    "cuda_device",
                    "internet_sockets_denied",
                    "model_readonly",
                    "runtime_readonly",
                )
            )
            and (self.adapter is None or result.get("adapter_readonly") is True)
            and result["Seccomp"] == "2"
            and result["NoNewPrivs"] == "1"
            and int(result["CapEff"], 16) == 0
            and result["cuda_init"] == result["cuda_count_status"] == 0
            and result["cuda_devices"] > 0
            and result["net_namespace"] != result["host_net_namespace"]
            and result["mount_namespace"] != result["host_mount_namespace"]
        )
        if not result["passed"]:
            raise CapabilityUnavailableError(
                "Sandbox/CUDA boundary did not qualify: " + json.dumps(result)
            )
        return result

    def _command(self) -> list[str]:
        settings = self.settings
        command = [
            "/runtime/" + str(self.executable.relative_to(self.runtime)),
            "--model",
            "/models/model.gguf",
            "--alias",
            self.alias,
            "--device",
            "CUDA0",
            "--host",
            "/ipc/llama.sock",
            "--no-webui",
            "--offline",
            "--verbose",
            "--ctx-size",
            str(settings.context_tokens),
            "--n-predict",
            str(settings.output_tokens),
            "--parallel",
            "1",
            "--threads",
            str(settings.threads),
            "--threads-batch",
            str(settings.threads),
            "--n-gpu-layers",
            settings.gpu_layers,
            "--fit",
            "on",
            "--fit-target",
            str(settings.fit_target_mib),
            "--flash-attn",
            settings.flash_attention,
            "--jinja",
            "--reasoning",
            "off",
            "--reasoning-budget",
            "0",
            "--seed",
            str(settings.seed),
            "--temp",
            "0",
        ]
        if settings.cpu_moe:
            command.append("--cpu-moe")
        elif settings.cpu_moe_layers is not None:
            command.extend(("--n-cpu-moe", str(settings.cpu_moe_layers)))
        if not settings.repack_weights:
            command.append("--no-repack")
        if settings.load_mode != "auto":
            command.extend(("--load-mode", settings.load_mode))
        if self.adapter is not None:
            command.extend(("--lora-scaled", f"/models/adapter.gguf:{self.adapter.scale}"))
        policy = getattr(self, "benchmark_cache_policy", None)
        return policy.command(command) if policy is not None else command

    def _cache_capability(self) -> dict[str, Any]:
        policy = self.benchmark_cache_policy
        assert policy is not None
        policy.verify_binary(self.executable)
        command = ["/runtime/" + str(self.executable.relative_to(self.runtime)), "--help"]
        args, descriptor = self._launch(command)
        try:
            probe = subprocess.run(
                args,
                pass_fds=(descriptor,),
                capture_output=True,
                timeout=15,
                check=False,
                env=launcher_environment(),
            )
        finally:
            os.close(descriptor)
        policy.verify_binary(self.executable)
        return policy.verify_help(probe.stdout, probe.stderr, probe.returncode)

    def _require_cache_proof(self) -> dict[str, Any]:
        try:
            if self._cache_guard is None:
                raise ValueError("Native cache-disabled owner has no startup proof")
            return self._cache_guard.check()
        except (OSError, ValueError) as error:
            self.close()
            raise CapabilityUnavailableError(str(error)) from error

    def start(self, *, timeout: float = 600) -> dict[str, Any]:
        cache_capability = None
        if getattr(self, "benchmark_cache_policy", None) is not None:
            try:
                cache_capability = self._cache_capability()
            except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                raise CapabilityUnavailableError(str(error)) from error
        args, descriptor = self._launch(self._command())
        self._log_stream = self.log.open("xb")
        if cache_capability is not None:
            self._cache_guard = CacheLogGuard(self.log)
        started = time.monotonic()
        try:
            self.process = subprocess.Popen(
                args,
                pass_fds=(descriptor,),
                stdin=subprocess.DEVNULL,
                stdout=self._log_stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=launcher_environment(),
            )
        finally:
            os.close(descriptor)
        deadline = started + timeout
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise CapabilityUnavailableError(
                    f"Sandbox model server exited {self.process.returncode}; inspect its retained log"
                )
            try:
                if self.request("GET", "/health", timeout=2).get("status") == "ok":
                    properties = self.request("GET", "/props", timeout=5)
                    if not properties.get("chat_template"):
                        raise CapabilityUnavailableError(
                            "Installed weights have no native chat template"
                        )
                    cache_proof = (
                        self._require_cache_proof() if cache_capability is not None else None
                    )
                    return {
                        "pid": self.process.pid,
                        "ready_seconds": round(time.monotonic() - started, 3),
                        "argv": args,
                        "properties": properties,
                        **(
                            {
                                "benchmark_cache_policy": cache_capability,
                                "cache_startup_proof": cache_proof,
                            }
                            if cache_capability is not None
                            else {}
                        ),
                        **({"specialist": self.verify_loaded_adapter()} if self.adapter else {}),
                    }
            except (OSError, TimeoutError):
                pass
            time.sleep(0.25)
        raise CapabilityUnavailableError(
            "Sandbox model server exceeded its bounded startup deadline"
        )

    def verify_loaded_adapter(self) -> dict[str, Any]:
        assert self.adapter is not None
        items = self._request_json("GET", "/lora-adapters", None, timeout=5)
        if (
            not isinstance(items, list)
            or len(items) != 1
            or not isinstance(item := items[0], dict)
            or type(item.get("id")) is not int
            or item["id"] != 0
            or item.get("path") != "/models/adapter.gguf"
            or type(item.get("scale")) not in (int, float)
            or not abs(item["scale"] - self.adapter.scale_milli / 1000) <= 1e-6
        ):
            raise CapabilityUnavailableError("Specialist adapter load or active scale not verified")
        return {"identity_sha256": self.adapter.identity, **self.adapter.evidence()}

    def request(
        self, method: str, path: str, payload: Any = None, *, timeout: float = 90
    ) -> dict[str, Any]:
        document = self._request_json(method, path, payload, timeout=timeout)
        if not isinstance(document, dict):
            raise CapabilityUnavailableError("Sandbox inference did not return an object")
        return document

    def _request_json(self, method: str, path: str, payload: Any, *, timeout: float) -> Any:
        policy = getattr(self, "benchmark_cache_policy", None)
        endpoint = path.partition("?")[0].rstrip("/")
        generations = {"/v1/chat/completions", "/v1/completions", "/completion", "/completions"}
        cache_checked = policy is not None and endpoint in generations
        if (
            policy is not None
            and method.upper() == "POST"
            and not cache_checked
            and endpoint not in {"/apply-template", "/tokenize", "/detokenize"}
        ):
            raise InvalidInputError("Unreviewed POST endpoint for cache-disabled benchmark")
        if cache_checked:
            try:
                policy.verify_wire(payload)
            except ValueError as error:
                raise InvalidInputError(str(error)) from error
            self._require_cache_proof()
        connection = _UnixConnection(self.socket_path, timeout)
        encoded = None if payload is None else json.dumps(payload, allow_nan=False).encode()
        try:
            connection.request(
                method, path, body=encoded, headers={"Content-Type": "application/json"}
            )
            response = connection.getresponse()
            raw = response.read(131073)
            if len(raw) > 131072 or (
                response.status != 200 and not (path == "/health" and response.status == 503)
            ):
                raise CapabilityUnavailableError(
                    f"Sandbox inference returned HTTP {response.status}: "
                    + raw[-500:].decode(errors="replace")
                )
            return json.loads(raw)
        finally:
            connection.close()
            if cache_checked:
                self._require_cache_proof()

    def close(self) -> dict[str, Any]:
        process = self.process
        if process is None:
            return {"started": False, "exit_verified": True}
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=10)
        if self._log_stream is not None:
            self._log_stream.close()
        if process.poll() is None:
            raise CapabilityUnavailableError("Sandbox server shutdown is unconfirmed")
        if self.socket_path.exists():
            self.socket_path.unlink()
        final_cache_proof = None
        if getattr(self, "benchmark_cache_policy", None) is not None:
            try:
                if self._cache_guard is None:
                    raise ValueError("Native cache-disabled owner has no startup proof")
                final_cache_proof = self._cache_guard.check()
            except (OSError, ValueError) as error:
                raise CapabilityUnavailableError(str(error)) from error
        return {
            "started": True,
            "pid": process.pid,
            "exit_code": process.returncode,
            "exit_verified": True,
            "socket_removed": not self.socket_path.exists(),
            **({"cache_final_proof": final_cache_proof} if final_cache_proof is not None else {}),
        }
