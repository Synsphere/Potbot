"""Own the optional, provisioned Windows Home CPU listener.

The local profile is data, never a command. Model pulls and generation are
outside this process. The checked provider still verifies model identity and
CPU residency on use.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

from potbot.dependencies import project_root
from potbot.domain.errors import DomainError
from potbot.models.hosted_policy import HostedPolicy
from potbot.models.providers.contracts import OLLAMA_CPU_ORIGIN
from potbot.windows_process_job import contain_service_process

# Only this provisioned Windows build is supported. The local profile alone
# cannot authorize a replacement executable.
BUILD = "v0.40.17"
BINARY_SHA256 = "929941de0cd0ef8fb95f9f2c7fe8f9645897942a6492539915a5383066b47207"
LISTENER = ("127.0.0.1", 11438)


def _file(root: Path, path: Path) -> Path:
    if not path.resolve(strict=True).is_relative_to(root) or not path.is_file():
        raise ValueError("Invalid local runtime path")
    return path


def _digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def verified_binary(root: Path, policy_path: Path) -> Path:
    root = root.resolve(strict=True)
    home = root / ".potbot"
    profile = _file(root, home / "local-cpu-research/runtime.json")
    with profile.open("rb") as source:
        raw = source.read(65537)
    if len(raw) > 65536:
        raise ValueError("Invalid local runtime profile")
    settings = json.loads(raw)
    if (
        not isinstance(settings, dict)
        or settings.get("origin") != OLLAMA_CPU_ORIGIN
        or settings.get("binary_sha256") != BINARY_SHA256
    ):
        raise ValueError("Unapproved local runtime")
    models = settings.get("models")
    if not isinstance(models, list) or not models:
        raise ValueError("Missing model pins")
    policy = HostedPolicy.read(policy_path)
    seen = set()
    for entry in models:
        name = entry.get("name") if isinstance(entry, dict) else None
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*:[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", name)
            or name in seen
        ):
            raise ValueError("Invalid model name")
        seen.add(name)
        family, tag = name.split(":")
        manifest = _file(
            root, root / "models/ollama-cpu/manifests/registry.ollama.ai/library" / family / tag
        )
        rule = policy.rule("ollama", name, "reasoning")
        if (
            not rule.ollama_manifest_sha256
            or entry.get("source_manifest_sha256") != rule.ollama_manifest_sha256
            or entry.get("local_manifest_sha256") != _digest(manifest)
        ):
            raise ValueError("Model pin mismatch")
        policy.verify_local_variant(name, rule.ollama_manifest_sha256)
    binary = _file(root, home / "runtime/ollama" / BUILD / "app/ollama.exe")
    if _digest(binary) != BINARY_SHA256:
        raise ValueError("Binary pin mismatch")
    return binary


def server_environment(root: Path, binary: Path) -> dict[str, str]:
    temp = root / ".potbot/local-cpu-research/tmp"
    temp.mkdir(exist_ok=True)
    if not temp.resolve(strict=True).is_relative_to(root.resolve(strict=True)):
        raise ValueError("Unexpected temporary directory")
    env = {
        name: os.environ[name]
        for name in (
            "SystemRoot",
            "WINDIR",
            "APPDATA",
            "LOCALAPPDATA",
            "USERPROFILE",
            "HOMEDRIVE",
            "HOMEPATH",
        )
        if name in os.environ
    }
    env.update(
        {
            "PATH": os.pathsep.join(
                (str(binary.parent), str(Path(env["SystemRoot"]) / "System32"))
            ),
            "OLLAMA_HOST": OLLAMA_CPU_ORIGIN.removeprefix("http://"),
            "OLLAMA_MODELS": str(root / "models/ollama-cpu"),
            "OLLAMA_NO_CLOUD": "1",
            "OLLAMA_NOPRUNE": "1",
            "OLLAMA_MAX_LOADED_MODELS": "1",
            "OLLAMA_NUM_PARALLEL": "1",
            "OLLAMA_CONTEXT_LENGTH": "8192",
            "OLLAMA_MAX_QUEUE": "2",
            "OLLAMA_KEEP_ALIVE": "1m",
            "OLLAMA_LOAD_TIMEOUT": "600s",
            "OLLAMA_IGPU_ENABLE": "false",
            "OLLAMA_LLM_LIBRARY": "cpu",
            "OLLAMA_VULKAN": "false",
            "CUDA_VISIBLE_DEVICES": "-1",
            "HIP_VISIBLE_DEVICES": "-1",
            "ROCR_VISIBLE_DEVICES": "-1",
            "GGML_VK_VISIBLE_DEVICES": "-1",
            "TEMP": str(temp),
            "TMP": str(temp),
            "TMPDIR": str(temp),
        }
    )
    return env


def occupied() -> bool:
    # Never take over, terminate, or send a request to an existing listener.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if sys.platform == "win32":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind(LISTENER)
        except OSError:
            return True
    return False


def serve(root: Path, policy: Path) -> None:
    binary = verified_binary(root, policy)
    env = server_environment(root, binary)
    # Ollama's own bind is final if another process wins the startup race.
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
    with subprocess.Popen(
        [str(binary), "serve"],
        cwd=binary.parent,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    ) as child:
        print(f"Local CPU server launched (pid {child.pid})", flush=True)
        code = child.wait()
        print(f"Local CPU server exited ({code})", flush=True)


def supervise(root: Path, policy: Path) -> None:
    backoff = 1
    waiting = False
    while True:
        started = time.monotonic()
        try:
            if occupied():
                if not waiting:
                    print("Local CPU port already in use. Waiting for release.", flush=True)
                waiting = True
                time.sleep(2)
                continue
            waiting = False
            serve(root, policy)
        except (DomainError, OSError, ValueError, KeyError, RecursionError) as error:
            print(f"Local CPU launch deferred ({type(error).__name__})", flush=True)
        if time.monotonic() - started >= 60:
            backoff = 1
        time.sleep(backoff)
        backoff = min(60, backoff * 2)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider-policy", type=Path, required=True)
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Windows Home only")
    contain_service_process()
    supervise(project_root(), args.provider_policy)


if __name__ == "__main__":
    main()
