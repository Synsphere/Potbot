"""Private CPU-only llama.cpp child, distinct from all native Ollama profiles.

One versioned manifest, one pinned GGUF, no listener or alternative ingress.
Only the manager's line protocol is accepted. Any failed operation terminates
the worker, leaving the broker's placement state uncertain rather than replaying.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import re
import sys
from contextlib import ExitStack
from pathlib import Path
from typing import Any, BinaryIO

PROFILE = "private-llamacpp-b12977-cpu-v1"
QWEN_PROFILE = "private-llamacpp-b12977-cpu-qwen35-nonthinking-v2"
QWEN_MODEL_SHA256 = "889ea3b9143cdc32146c7d530ce5f3d452ec18069086f6f4167ce9ae72a9691f"
QWEN_TEMPLATE_SHA256 = "273d8e0e683b885071fb17e08d71e5f2a5ddfb5309756181681de4f5a1822d80"
MAX_FRAME = 24 * 1024 * 1024
MAX_TEXT = 1024 * 1024
REQUIRED_DLLS = {"llama.dll", "ggml.dll", "ggml-base.dll", "libomp.dll", "ggml-cpu-x64.dll"}


def strict_json(raw: bytes) -> Any:
    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate_field")
            result[key] = value
        return result

    return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: _invalid())


def _invalid() -> None:
    raise ValueError("unsupported_constant")


def absolute_path(value: Any) -> Path:
    if type(value) is not str:
        raise ValueError("invalid_path")
    path = Path(value)
    if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("invalid_path")
    return path


def locked_pin(path: Path, digest: str) -> BinaryIO:
    """Keep a Windows read-only, deny-write/delete file handle through use."""
    if type(digest) is not str or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("invalid_digest")
    if sys.platform == "win32":
        import msvcrt

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        create.restype = ctypes.c_void_p
        handle = create(str(path), 0x80000000, 1, None, 3, 0x80, None)
        if handle is None or handle == ctypes.c_void_p(-1).value:
            raise ValueError("artifact_lock_failed")
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except BaseException:
            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel.CloseHandle(handle)
            raise
        source = os.fdopen(fd, "rb")
    else:
        # Fixture only; Bridge rejects non-Windows runtimes.
        source = path.open("rb")
    try:
        if hashlib.file_digest(source, "sha256").hexdigest() != digest:
            raise ValueError("artifact_digest_mismatch")
        return source
    except BaseException:
        source.close()
        raise


def render_qwen35_nonthinking(system: str | None, user: str) -> str:
    """Exact pinned template's plain text system/user subset, thinking disabled."""
    # Reserved protocol delimiters are not permitted as user/system text.
    reserved = (
        "<|im_start|>",
        "<|im_end|>",
        "<think>",
        "</think>",
        "<tool_response>",
        "</tool_response>",
        "<tool_call>",
        "</tool_call>",
        "<|vision_start|>",
        "<|vision_end|>",
    )
    for value in (system, user):
        if value is not None and any(marker in value for marker in reserved):
            raise ValueError("reserved_template_marker")
    if not user.strip():
        raise ValueError("empty_user_message")
    prefix = "" if system is None else "<|im_start|>system\n" + system.strip() + "<|im_end|>\n"
    rendered = (
        prefix
        + "<|im_start|>user\n"
        + user.strip()
        + "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
    )
    if len(rendered.encode("utf-8")) > MAX_TEXT:
        raise ValueError("template_length_limit")
    return rendered


class Bridge:
    """All by-value upstream structs stay on the C++ side of the ABI."""

    def __init__(self, bridge: Path, dlls: dict[str, Path], *, require_qwen: bool = False):
        if sys.platform != "win32":
            raise ValueError("unsupported_platform")
        self.dlls = dlls
        self.lib = ctypes.CDLL(str(bridge), winmode=0x100 | 0x800)
        specs = {
            "pb_probe": ([ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p], ctypes.c_int),
            "pb_create_cpu": (
                [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_char_p],
                ctypes.c_void_p,
            ),
            "pb_load": (
                [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_int32],
                ctypes.c_uint64,
            ),
            "pb_unload": ([ctypes.c_void_p], ctypes.c_int),
            "pb_destroy": ([ctypes.c_void_p], None),
            "pb_model_template": ([ctypes.c_void_p], ctypes.c_char_p),
            "pb_generate_rendered": (
                [
                    ctypes.c_void_p,
                    ctypes.c_char_p,
                    ctypes.c_int32,
                    ctypes.c_int32,
                    ctypes.c_void_p,
                    ctypes.c_int32,
                    ctypes.POINTER(ctypes.c_int32),
                    ctypes.POINTER(ctypes.c_int32),
                ],
                ctypes.c_int,
            ),
            "pb_generate": (
                [
                    ctypes.c_void_p,
                    ctypes.c_char_p,
                    ctypes.c_char_p,
                    ctypes.c_int32,
                    ctypes.c_void_p,
                    ctypes.c_int32,
                    ctypes.POINTER(ctypes.c_int32),
                    ctypes.POINTER(ctypes.c_int32),
                ],
                ctypes.c_int,
            ),
        }
        for name, (args, result) in specs.items():
            try:
                function = getattr(self.lib, name)
            except AttributeError:
                if not require_qwen and name in ("pb_model_template", "pb_generate_rendered"):
                    continue
                raise ValueError("bridge_profile_export_missing") from None
            function.argtypes = args
            function.restype = result
        self.engine = None

    def probe(self) -> bool:
        return (
            self.lib.pb_probe(
                str(self.dlls["llama.dll"]),
                str(self.dlls["ggml.dll"]),
                str(self.dlls["ggml-base.dll"]),
            )
            == 1
        )

    def load(self, path: Path, context: int, threads: int) -> int:
        if self.engine is None:
            self.engine = self.lib.pb_create_cpu(
                str(self.dlls["llama.dll"]),
                str(self.dlls["ggml.dll"]),
                str(self.dlls["ggml-base.dll"]),
                str(self.dlls["ggml-cpu-x64.dll"]).encode("utf-8"),
            )
        if not self.engine:
            raise ValueError("cpu_backend_unavailable")
        size = self.lib.pb_load(self.engine, str(path).encode("utf-8"), context, threads)
        if not size:
            raise ValueError("model_load_failed")
        return int(size)

    def unload(self) -> None:
        if self.engine is not None and self.lib.pb_unload(self.engine) != 1:
            raise ValueError("unload_failed")
        # Keep the verified CPU backend/DLL set alive for the child lifetime;
        # release the context and model only. ggml's process-global terminate
        # handler must never point into a DLL unloaded mid-process.

    def close(self) -> None:
        if self.engine is not None:
            self.lib.pb_destroy(self.engine)
            self.engine = None

    def template_sha256(self) -> str:
        if self.engine is None:
            raise ValueError("model_not_loaded")
        template = self.lib.pb_model_template(self.engine)
        if not template:
            raise ValueError("missing_model_template")
        return hashlib.sha256(template).hexdigest()

    def _generate(
        self, function: Any, arguments: tuple[Any, ...], limit: int
    ) -> tuple[str, int, int, str]:
        if self.engine is None:
            raise ValueError("model_not_loaded")
        output = ctypes.create_string_buffer(MAX_TEXT)
        prompt, generated = ctypes.c_int32(), ctypes.c_int32()
        result = function(
            self.engine,
            *arguments,
            limit,
            output,
            len(output),
            ctypes.byref(prompt),
            ctypes.byref(generated),
        )
        if result not in (1, 2):
            raise ValueError("generation_failed")
        return (
            output.value.decode("utf-8", errors="strict"),
            prompt.value,
            generated.value,
            "stop" if result == 1 else "length",
        )

    def generate(self, system: str, user: str, limit: int) -> tuple[str, int, int, str]:
        return self._generate(
            self.lib.pb_generate, (system.encode("utf-8"), user.encode("utf-8")), limit
        )

    def generate_rendered(self, text: str, limit: int) -> tuple[str, int, int, str]:
        data = text.encode("utf-8")
        return self._generate(self.lib.pb_generate_rendered, (data, len(data)), limit)


class Worker:
    def __init__(self, manifest: dict[str, Any], engine: Any):
        if (
            type(manifest) is not dict
            or set(manifest)
            != {
                "profile",
                "name",
                "gguf",
                "gguf_sha256",
                "context",
                "threads",
                "seed",
                "bridge",
                "bridge_sha256",
                "dlls",
            }
            or manifest["profile"] not in (PROFILE, QWEN_PROFILE)
            or type(manifest["name"]) is not str
            or not re.fullmatch(r"private-llamacpp:[a-z0-9_.-]+", manifest["name"])
            or type(manifest["context"]) is not int
            or not 512 <= manifest["context"] <= 32768
            or type(manifest["threads"]) is not int
            or not 1 <= manifest["threads"] <= 64
            or type(manifest["seed"]) is not int
            or not 0 <= manifest["seed"] <= 2**32 - 1
        ):
            raise ValueError("invalid_manifest")
        self.profile = manifest["profile"]
        self.name = manifest["name"]
        self.path = absolute_path(manifest["gguf"])
        self.digest = manifest["gguf_sha256"]
        if type(self.digest) is not str or not re.fullmatch("[a-f0-9]{64}", self.digest):
            raise ValueError("invalid_digest")
        # Existing content-addressed Ollama blobs can be read in place without
        # copying or renaming the source. This does not reuse Ollama evidence.
        named_blob = self.path.name == "sha256-" + self.digest
        if (self.path.suffix.lower() != ".gguf" and not named_blob) or re.search(
            r"-\d{5}-of-\d{5}\.gguf$", self.path.name
        ):
            raise ValueError("single_gguf_required")
        if self.profile == QWEN_PROFILE and self.digest != QWEN_MODEL_SHA256:
            raise ValueError("qwen_profile_model_mismatch")
        self.context, self.threads, self.seed = (
            manifest["context"],
            manifest["threads"],
            manifest["seed"],
        )
        self.engine = engine
        self.size = 0
        self.model_lock: BinaryIO | None = None
        self.options = {"num_ctx": self.context, "num_thread": self.threads, "num_gpu": 0}

    def close_model(self) -> None:
        self.engine.unload()
        if self.model_lock is not None:
            self.model_lock.close()
            self.model_lock = None
        self.size = 0

    def handle(self, method: str, path: str, raw: bytes) -> dict[str, Any]:
        if method == "GET" and not raw:
            if path == "/api/version":
                return {"version": self.profile}
            row = {"name": self.name, "model": self.name, "digest": self.digest}
            if path == "/api/tags":
                return {"models": [row]}
            if path == "/api/ps":
                return {"models": [{**row, "size": self.size, "size_vram": 0}] if self.size else []}
        if method != "POST" or path != "/api/chat":
            raise ValueError("unknown_operation")
        body = strict_json(raw)
        if (
            type(body) is not dict
            or body.get("model") != self.name
            or body.get("stream") is not False
            or type(body.get("messages")) is not list
        ):
            raise ValueError("invalid_request")
        messages = body["messages"]
        if not messages:
            if (
                set(body) == {"model", "stream", "messages", "keep_alive"}
                and type(body["keep_alive"]) is int
                and body["keep_alive"] == 0
            ):
                self.close_model()
                return {"model": self.name, "done": True, "done_reason": "unload"}
            if (
                set(body) != {"model", "stream", "messages", "keep_alive", "options"}
                or body["keep_alive"] != "60s"
                or type(body["options"]) is not dict
                or body["options"] != self.options
                or any(type(value) is not int for value in body["options"].values())
                or self.size
            ):
                raise ValueError("invalid_load")
            self.model_lock = locked_pin(self.path, self.digest)
            self.model_lock.seek(0)
            if self.model_lock.read(4) != b"GGUF":
                raise ValueError("invalid_gguf_magic")
            self.size = self.engine.load(self.path, self.context, self.threads)
            if type(self.size) is not int or self.size <= 0:
                raise ValueError("load_unverified")
            if (
                self.profile == QWEN_PROFILE
                and self.engine.template_sha256() != QWEN_TEMPLATE_SHA256
            ):
                raise ValueError("qwen_template_hash_mismatch")
            return {"model": self.name, "done": True, "done_reason": "load"}
        if (
            not self.size
            or set(body) != {"model", "stream", "messages", "keep_alive", "options", "think"}
            or body["think"] is not False
            or body["keep_alive"] != "60s"
        ):
            raise ValueError("invalid_generation")
        options = body["options"]
        if (
            type(options) is not dict
            or set(options) != {*self.options, "temperature", "seed", "num_predict"}
            or any(type(options[k]) is not int or options[k] != v for k, v in self.options.items())
            or type(options["seed"]) is not int
            or options["seed"] != self.seed
            or type(options["temperature"]) not in (int, float)
            or options["temperature"] != 0
            or type(options["num_predict"]) is not int
            or not 1 <= options["num_predict"] <= min(8192, self.context)
        ):
            raise ValueError("invalid_generation_profile")
        roles = ["user"] if len(messages) == 1 else ["system", "user"]
        if len(messages) != len(roles):
            raise ValueError("invalid_messages")
        for item, role in zip(messages, roles, strict=True):
            if (
                type(item) is not dict
                or set(item) != {"role", "content"}
                or item["role"] != role
                or type(item["content"]) is not str
                or "\0" in item["content"]
                or len(item["content"].encode("utf-8")) > MAX_TEXT
            ):
                raise ValueError("invalid_messages")
        system = messages[0]["content"] if len(messages) == 2 else None
        user = messages[-1]["content"]
        if self.profile == QWEN_PROFILE:
            if self.engine.template_sha256() != QWEN_TEMPLATE_SHA256:
                raise ValueError("qwen_template_hash_mismatch")
            rendered = render_qwen35_nonthinking(system, user)
            text, prompts, generated, reason = self.engine.generate_rendered(
                rendered, options["num_predict"]
            )
            if any(
                marker in text.casefold()
                for marker in (
                    "<think>",
                    "</think>",
                    "<|im_start|>",
                    "<|im_end|>",
                    "<tool_call>",
                    "</tool_call>",
                )
            ):
                # This is a model failure, not an adapter success. Never strip
                # emitted reasoning or pass it off as a compliant response.
                raise ValueError("unexpected_thinking_output")
        else:
            text, prompts, generated, reason = self.engine.generate(
                system or "", user, options["num_predict"]
            )
        return {
            "model": self.name,
            "done": True,
            "done_reason": reason,
            "message": {"role": "assistant", "content": text},
            "prompt_eval_count": prompts,
            "eval_count": generated,
        }


def main(path: Path, *, probe_only: bool = False) -> None:
    with ExitStack() as locks:
        _run_locked(path, locks, probe_only=probe_only)


def _run_locked(path: Path, locks: ExitStack, *, probe_only: bool) -> None:
    manifest = strict_json(path.read_bytes())
    bridge = absolute_path(manifest["bridge"])
    locks.enter_context(locked_pin(bridge, manifest["bridge_sha256"]))
    if set(manifest["dlls"]) != REQUIRED_DLLS:
        raise ValueError("invalid_runtime_inventory")
    dlls = {}
    for name, item in manifest["dlls"].items():
        if type(item) is not dict or set(item) != {"path", "sha256"}:
            raise ValueError("invalid_runtime_artifact")
        dll = absolute_path(item["path"])
        if dll.name != name:
            raise ValueError("runtime_name_mismatch")
        locks.enter_context(locked_pin(dll, item["sha256"]))
        dlls[name] = dll
    if len({p.parent for p in dlls.values()}) != 1:
        raise ValueError("runtime_directory_mismatch")
    engine = Bridge(bridge, dlls, require_qwen=manifest["profile"] == QWEN_PROFILE)
    worker = Worker(manifest, engine)
    if not engine.probe():
        raise ValueError("native_abi_probe_failed")
    if probe_only:
        print(worker.profile + ": ABI probe passed")
        return
    try:
        while raw := sys.stdin.buffer.readline(MAX_FRAME + 1):
            if len(raw) > MAX_FRAME or not raw.endswith(b"\n"):
                raise ValueError("invalid_frame")
            frame = strict_json(raw)
            if (
                type(frame) is not dict
                or set(frame) != {"id", "method", "path", "payload"}
                or not isinstance(frame["id"], str)
                or not re.fullmatch("[a-f0-9]{32}", frame["id"])
            ):
                raise ValueError("invalid_frame")
            result = worker.handle(
                frame["method"], frame["path"], base64.b64decode(frame["payload"], validate=True)
            )
            wire = (
                json.dumps(
                    {"id": frame["id"], "result": result}, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")
                + b"\n"
            )
            sys.stdout.buffer.write(wire)
            sys.stdout.buffer.flush()
    finally:
        try:
            worker.close_model()
        finally:
            engine.close()


if __name__ == "__main__":
    # No traceback or input data in protocol output. Nonzero exit is uncertainty.
    try:
        if len(sys.argv) not in (2, 3) or (len(sys.argv) == 3 and sys.argv[2] != "--abi-probe"):
            raise ValueError("invalid_arguments")
        main(absolute_path(sys.argv[1]), probe_only=len(sys.argv) == 3)
    except Exception:
        os._exit(1)
