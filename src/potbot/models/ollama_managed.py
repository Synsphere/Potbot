"""Supervise explicitly provisioned, policy-bound Windows Ollama listeners.

No model is loaded, pulled or queried by this manager. Admission and generation
remain with the existing router and checked provider.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from potbot.dependencies import project_root
from potbot.domain.errors import DomainError
from potbot.domain.serialization import content_hash
from potbot.models import ollama_service
from potbot.models.hosted_policy import HostedPolicy
from potbot.models.ollama_runner import DEFAULT_OLLAMA_RUNNER, LocalOllamaRunner
from potbot.models.owner_bound_transport import ModelPin
from potbot.models.owner_pin_registry import OwnerPublisher
from potbot.windows_process_job import contain_service_process

PROFILE_DIRECTORY = ".potbot/local-runners"
MAX_DOCUMENT = 65536
SHA = re.compile(r"[0-9a-f]{64}")
TAG = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*:[a-zA-Z0-9_-][a-zA-Z0-9_.-]*")


@dataclass(frozen=True)
class VerifiedRunner:
    runner: LocalOllamaRunner
    binary: Path
    store: Path


def profile_path(root: Path, port: int) -> Path:
    return root / PROFILE_DIRECTORY / f"{port}.json"


def configured_ports(root: Path, policy_path: Path) -> tuple[int, ...]:
    """Only policy-declared, separately provisioned ports can become children."""
    if not (root / PROFILE_DIRECTORY).is_dir():
        return ()
    return tuple(
        runner.port
        for runner in HostedPolicy.read(policy_path).local_runners()
        if runner != DEFAULT_OLLAMA_RUNNER and profile_path(root, runner.port).is_file()
    )


def _document(root: Path, path: Path) -> Any:
    path = ollama_service._file(root, path)
    with path.open("rb") as source:
        raw = source.read(MAX_DOCUMENT + 1)
    if len(raw) > MAX_DOCUMENT:
        raise ValueError("Oversized local runner document")
    return json.loads(raw)


def _sha(value: object) -> str:
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise ValueError("Invalid local model pin")
    return value


def _manifest(root: Path, path: Path, expected: str) -> dict[str, Any]:
    path = ollama_service._file(root, path)
    if path.stat().st_size > MAX_DOCUMENT or ollama_service._digest(path) != expected:
        raise ValueError("Local manifest pin mismatch")
    data = _document(root, path)
    if (
        not isinstance(data, dict)
        or data.get("schemaVersion") != 2
        or not isinstance(data.get("config"), dict)
        or not isinstance(data.get("layers"), list)
        or not data["layers"]
        or len(data["layers"]) > 512
    ):
        raise ValueError("Invalid local model manifest")
    return data


def _check_blobs(store: Path, manifest: dict[str, Any], source_pin: str) -> bool:
    """Check local layer presence/length without reading gigabytes at startup.

    The manifests are hash-pinned; the provider still checks the exposed
    manifest digest and measured residency before generation.
    """
    source_found = False
    for row in [manifest["config"], *manifest["layers"]]:
        if not isinstance(row, dict):
            raise ValueError("Malformed local model layer")
        digest = row.get("digest")
        if not isinstance(digest, str) or not digest.startswith("sha256:"):
            raise ValueError("Invalid local model layer digest")
        pin = _sha(digest.removeprefix("sha256:"))
        size = row.get("size")
        if type(size) is not int or size < 0:
            raise ValueError("Invalid local model layer size")
        blob = ollama_service._file(store, store / "blobs" / f"sha256-{pin}")
        if blob.stat().st_size != size:
            raise ValueError("Local model layer missing or incomplete")
        if pin == source_pin:
            if size > MAX_DOCUMENT or ollama_service._digest(blob) != pin:
                raise ValueError("Invalid source manifest blob")
            source_found = True
    return source_found


def _verify_model(store: Path, name: str, source: str, local: str) -> None:
    family, tag = name.split(":")
    # Ollama 0.40.17 supports both its original registry layout and v2.
    # V2 is the exposed source digest even when a local legacy wrapper exists.
    v2 = store / "manifests-v2/ollama.com/library" / family / tag
    legacy = store / "manifests/registry.ollama.ai/library" / family / tag
    if v2.exists():
        _check_blobs(store, _manifest(store, v2, source), source)
    if legacy.exists():
        wrapped = _manifest(store, legacy, local)
        source_found = _check_blobs(store, wrapped, source)
        if local != source and not source_found:
            raise ValueError("Legacy manifest does not bind the source digest")
    elif not v2.exists() or local != source:
        raise ValueError("Missing pinned local manifest")


def verified_runner(root: Path, policy_path: Path, port: int) -> VerifiedRunner:
    root = root.resolve(strict=True)
    data = _document(root, profile_path(root, port))
    required = {"runner", "binary_sha256", "model_store", "models"}
    if not isinstance(data, dict) or set(data) != required:
        raise ValueError("Invalid managed runner profile")
    runner = LocalOllamaRunner.from_dict(data["runner"])
    if runner.port != port or runner == DEFAULT_OLLAMA_RUNNER:
        raise ValueError("Managed runner endpoint mismatch")
    if data["binary_sha256"] != ollama_service.BINARY_SHA256:
        raise ValueError("Unapproved local runtime")
    binary = ollama_service._file(
        root, root / ".potbot/runtime/ollama" / ollama_service.BUILD / "app/ollama.exe"
    )
    if ollama_service._digest(binary) != ollama_service.BINARY_SHA256:
        raise ValueError("Binary pin mismatch")
    supplied = data["model_store"]
    if not isinstance(supplied, str):
        raise ValueError("Invalid local model store")
    store = Path(supplied)
    if (
        not store.is_absolute()
        or store.parent == store
        or store.resolve(strict=True) != store
        or not store.is_dir()
        or not (store / "blobs").is_dir()
    ):
        raise ValueError("Local model store must be an explicit canonical directory")
    policy = HostedPolicy.read(policy_path)
    if runner not in policy.local_runners():
        raise ValueError("Runner is not registered in operator policy")
    allowed = {
        rule.model: rule
        for rule in policy.rules
        if rule.provider == "ollama" and rule.ollama_runner == runner
    }
    models = data["models"]
    if not isinstance(models, list) or not models or len(models) > 128:
        raise ValueError("Missing or oversized model pins")
    seen: set[str] = set()
    for entry in models:
        if not isinstance(entry, dict) or set(entry) != {
            "name",
            "source_manifest_sha256",
            "local_manifest_sha256",
        }:
            raise ValueError("Invalid managed model record")
        name = entry["name"]
        if not isinstance(name, str) or not TAG.fullmatch(name) or name in seen:
            raise ValueError("Invalid or duplicate managed model name")
        seen.add(name)
        source = _sha(entry["source_manifest_sha256"])
        local = _sha(entry["local_manifest_sha256"])
        rule = allowed.get(name)
        if rule is None or rule.ollama_manifest_sha256 != source:
            raise ValueError("Managed model pin differs from operator policy")
        policy.verify_local_variant(name, source)
        _verify_model(store, name, source, local)
    if seen != allowed.keys():
        raise ValueError("Profile does not cover the exact policy runner inventory")
    return VerifiedRunner(runner, binary, store)


def server_environment(root: Path, verified: VerifiedRunner) -> dict[str, str]:
    root = root.resolve(strict=True)
    directory = profile_path(root, verified.runner.port).parent
    temp = directory / f"{verified.runner.port}-tmp"
    if not directory.resolve(strict=True).is_relative_to(root):
        raise ValueError("Unexpected local runner profile directory")
    temp.mkdir(exist_ok=True)
    if not temp.resolve(strict=True).is_relative_to(root):
        raise ValueError("Unexpected temporary directory")
    # Keep the same restricted environment as the legacy CPU service.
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
                (str(verified.binary.parent), str(Path(env["SystemRoot"]) / "System32"))
            ),
            "OLLAMA_HOST": f"127.0.0.1:{verified.runner.port}",
            "OLLAMA_MODELS": str(verified.store),
            "OLLAMA_NO_CLOUD": "1",
            "OLLAMA_NOPRUNE": "1",
            "OLLAMA_MAX_LOADED_MODELS": "1",
            "OLLAMA_NUM_PARALLEL": "1",
            "OLLAMA_MAX_QUEUE": "2",
            "OLLAMA_CONTEXT_LENGTH": "8192",
            "OLLAMA_KEEP_ALIVE": "1m",
            "OLLAMA_LOAD_TIMEOUT": "600s",
            "OLLAMA_IGPU_ENABLE": "false",
            "OLLAMA_VULKAN": "false",
            "CUDA_VISIBLE_DEVICES": "0" if verified.runner.device == "gpu" else "-1",
            "HIP_VISIBLE_DEVICES": "-1",
            "ROCR_VISIBLE_DEVICES": "-1",
            "GGML_VK_VISIBLE_DEVICES": "-1",
            "TEMP": str(temp),
            "TMP": str(temp),
            "TMPDIR": str(temp),
        }
    )
    if verified.runner.device == "cpu":
        env["OLLAMA_LLM_LIBRARY"] = "cpu"
    return env


def occupied(port: int) -> bool:
    """Do not attach to, probe over HTTP or stop any pre-existing listener."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if sys.platform == "win32":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return True
    return False


def _publication_inputs(
    root: Path, policy_path: Path, verified: VerifiedRunner
) -> tuple[str, tuple[ModelPin, ...]]:
    """Pin the full startup/store and generation configuration; no model load."""
    policy = HostedPolicy.read(policy_path)
    document = _document(root, profile_path(root, verified.runner.port))
    models = []
    for rule in policy.rules:
        if rule.provider != "ollama" or rule.ollama_runner != verified.runner:
            continue
        if rule.ollama_generation is None or rule.ollama_manifest_sha256 is None:
            raise ValueError("Managed owner has no exact generation pin")
        models.append(ModelPin(rule.model, rule.ollama_manifest_sha256, rule.ollama_generation))
    if not models or verified_runner(root, policy_path, verified.runner.port) != verified:
        raise ValueError("Managed owner profile changed")
    if (
        HostedPolicy.read(policy_path).fingerprint != policy.fingerprint
        or _document(root, profile_path(root, verified.runner.port)) != document
    ):
        raise ValueError("Managed owner profile changed")
    return content_hash([policy.fingerprint, document]), tuple(models)


def serve(root: Path, policy: Path, port: int, publisher: OwnerPublisher | None = None) -> None:
    verified = verified_runner(root, policy, port)
    env = server_environment(root, verified)
    inputs = None
    if publisher is not None:
        try:
            inputs = _publication_inputs(root, policy, verified)
        except (DomainError, OSError, ValueError, KeyError, RecursionError):
            print(f"Managed Ollama {port} owner publication held", flush=True)
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS
    # Recheck occupation after the verification work. The child's exclusive
    # bind remains authoritative if another process wins the race.
    if occupied(port):
        raise ValueError("Managed runner port is occupied")
    with subprocess.Popen(
        [str(verified.binary), "serve"],
        cwd=verified.binary.parent,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    ) as child:
        print(f"Managed Ollama {port} launched (pid {child.pid})", flush=True)
        try:
            if publisher is not None and inputs is not None:
                try:
                    if _publication_inputs(root, policy, verified) != inputs:
                        raise ValueError("Managed owner profile changed")
                    publisher.publish(
                        verified.runner,
                        child.pid,
                        verified.binary,
                        ollama_service.BINARY_SHA256,
                        *inputs,
                    )
                except (DomainError, ImportError, OSError, ValueError, KeyError, RecursionError):
                    print(f"Managed Ollama {port} owner publication held", flush=True)
            print(f"Managed Ollama {port} exited ({child.wait()})", flush=True)
        finally:
            if publisher is not None:
                try:
                    publisher.revoke()
                except (DomainError, ImportError, OSError, ValueError):
                    print(f"Managed Ollama {port} owner revocation held", flush=True)


def supervise(root: Path, policy: Path, port: int, publisher: OwnerPublisher | None = None) -> None:
    delay = 1
    while True:
        started = time.monotonic()
        try:
            if occupied(port):
                raise ValueError("Managed runner port is occupied")
            if publisher is None:
                serve(root, policy, port)
            else:
                serve(root, policy, port, publisher)
        except (DomainError, OSError, ValueError, KeyError, RecursionError) as error:
            # No model store path, configuration content or credential leaks.
            print(f"Managed Ollama {port} launch deferred ({type(error).__name__})", flush=True)
        if time.monotonic() - started >= 60:
            delay = 1
        time.sleep(delay)
        delay = min(60, delay * 2)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider-policy", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    if os.name != "nt" or not 1 <= args.port <= 65535 or args.port == DEFAULT_OLLAMA_RUNNER.port:
        parser.error("An explicit nondefault Windows Home port is required")
    contain_service_process()
    try:
        publisher = OwnerPublisher.from_environment(args.port)
    except (DomainError, OSError, ValueError, KeyError):
        publisher = None
        print(f"Managed Ollama {args.port} owner publisher held", flush=True)
    supervise(project_root(), args.provider_policy, args.port, publisher)


if __name__ == "__main__":
    main()
