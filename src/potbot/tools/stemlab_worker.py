#!/usr/bin/python3 -I
"""Offline StemLab worker for Potbot's existing typed, supervised tool Cogs.

Install this file as an immutable executable in a qualified Python 3.13 image
with StemLab. Media is relative to the admitted Agent home; models are an
operator-selected mount. Neither is selected by a model's host path.
"""

from __future__ import annotations

import contextlib
import json
import sys
from importlib import import_module
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID

EXECUTABLE = "/usr/local/libexec/potbot-stemlab"
OPERATION = "syn://thing/potbot-stemlab-analysis-v1"
REQUEST = "syn://type/potbot-stemlab-request-v1"
RESULT = "syn://type/potbot-stemlab-result-v1"
PROFILES = ("metadata", "sonic", "pitch")
WIRE_LIMIT = 16_000


def validate_request(value: Any) -> dict[str, Any]:
    if (
        not isinstance(value, dict)
        or not {"path", "profile"} <= set(value)
        or set(value) - {"path", "profile", "allow_downloads"}
    ):
        raise ValueError("StemLab requires path and profile")
    if type(value.get("allow_downloads", True)) is not bool:
        raise ValueError("allow_downloads must be boolean")
    path = value["path"]
    if (
        not isinstance(path, str)
        or not 1 <= len(path) <= 512
        or any(ord(c) < 32 for c in path)
        or "\\" in path
        or ":" in path
        or path.startswith("/")
        or any(p in {"", ".", ".."} for p in path.split("/"))
    ):
        raise ValueError("StemLab needs a relative physical audio file")
    if value["profile"] not in PROFILES:
        raise ValueError("Unknown StemLab profile")
    return value


def _source(root: Path, relative: str) -> Path:
    root = root.resolve(strict=True)
    selected = root
    for part in PurePosixPath(relative).parts:
        selected = selected / part
        if selected.is_symlink() or (hasattr(selected, "is_junction") and selected.is_junction()):
            raise ValueError("StemLab media paths may not follow links")
    selected = selected.resolve(strict=True)
    if not selected.is_relative_to(root) or not selected.is_file():
        raise ValueError("StemLab media is outside its admitted home")
    return selected


def execute_request(value: dict[str, Any], *, home: Path, models_dir: Path) -> dict[str, Any]:
    import hashlib

    from potbot.tools.temporary import TemporaryDirectory

    value = validate_request(value)
    path = _source(home, value["path"])
    if path.stat().st_size > 256 * 1024**2:
        raise ValueError("Audio exceeds 256 MiB allowance")
    with contextlib.redirect_stdout(sys.stderr):
        info = import_module("stemlab.audio").audio_info(path)
        if not 0 < info["duration_seconds"] <= 600 or not 1 <= info["num_channels"] <= 2:
            raise ValueError("Audio must be mono/stereo and at most ten minutes")
        if not 8000 <= info["sample_rate"] <= 96000:
            raise ValueError("Unsupported sample rate")
        summary = None
        if value["profile"] == "sonic":
            # Scratch belongs to the admitted home, never the host temp default.
            with TemporaryDirectory(prefix=".stemlab-", dir=home) as scratch:
                summary = import_module("stemlab.analysis.sonic").analyze_sonic_features(
                    path, Path(scratch)
                )
                summary = {key: summary[key] for key in ("loudness", "timbre", "stereo")}
        if value["profile"] == "pitch":
            import os
            from uuid import uuid4

            # Caches stay in this owning workspace's models directory. Never
            # follow a model-selected or pre-existing redirected cache root.
            cache = models_dir
            if cache.is_symlink() or (hasattr(cache, "is_junction") and cache.is_junction()):
                raise ValueError("Model cache must be a physical project directory")
            cache.mkdir(parents=True, exist_ok=True)
            output = home / ("stemlab-evidence-" + uuid4().hex)
            env = {
                "HF_HOME": str(cache / "huggingface"),
                "HUGGINGFACE_HUB_CACHE": str(cache / "huggingface" / "hub"),
                "TORCH_HOME": str(cache / "torch"),
                "XDG_CACHE_HOME": str(cache / "cache"),
            }
            previous = {key: os.environ.get(key) for key in env}
            try:
                os.environ.update(env)
                evidence = import_module("stemlab.analysis.evidence")
                report = evidence.analyze_evidence(
                    path,
                    output,
                    config=evidence.EvidenceConfig(
                        models=("swift_f0",),
                        target="master",
                        device="cpu",
                        allow_downloads=value.get("allow_downloads", True),
                        timeout_seconds=300,
                    ),
                    explicit_audio=True,
                )
                summary = {
                    "status": report["status"],
                    "results_path": output.name,
                    "model": "swift_f0",
                    "completed_count": report["completed_count"],
                    "allow_downloads": value.get("allow_downloads", True),
                }
            finally:
                for key, original in previous.items():
                    if original is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = original
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024**2):
            digest.update(block)
    return {
        "schema": "potbot.stemlab-analysis/1",
        "stemlab_version": import_module("stemlab").__version__,
        "profile": value["profile"],
        "source_sha256": digest.hexdigest(),
        "audio": info,
        "summary": summary,
        "limits": "Measurements only; no approved lyrics, timing or certified true-peak authority.",
    }


def encode_result(value: dict[str, Any]) -> bytes:
    raw = json.dumps(
        {"schema_version": 1, "type_ref": RESULT, "value": value},
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    if len(raw) > WIRE_LIMIT:
        raise ValueError("StemLab result exceeds wire limit")
    return raw


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate StemLab request key")
    return result


def main() -> int:
    try:
        if len(sys.argv) != 2:
            raise ValueError("Missing installed model mount")
        models = PurePosixPath(sys.argv[1])
        if (
            not (models.is_relative_to("/models") or models.is_relative_to("/var/ai/models"))
            or ".." in models.parts
        ):
            raise ValueError("StemLab requires its installed model mount")
        raw = sys.stdin.buffer.read(WIRE_LIMIT + 1)
        if len(raw) > WIRE_LIMIT:
            raise ValueError("StemLab request exceeds bound")
        wire = json.loads(
            raw,
            object_pairs_hook=_unique,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Non-finite JSON")),
        )
        if (
            not isinstance(wire, dict)
            or set(wire) != {"schema_version", "operation_ref", "input", "invocation_id"}
            or type(wire["schema_version"]) is not int
            or wire["schema_version"] != 1
            or wire["operation_ref"] != OPERATION
            or str(UUID(wire["invocation_id"])) != wire["invocation_id"]
            or not isinstance(wire["input"], dict)
            or set(wire["input"]) != {"type_ref", "value"}
            or wire["input"]["type_ref"] != REQUEST
        ):
            raise ValueError("StemLab received a different typed invocation")
        value = execute_request(wire["input"]["value"], home=Path.cwd(), models_dir=Path(models))
        response = encode_result(value)
    except (ImportError, OSError, ValueError, KeyError, TypeError, RecursionError):
        print("StemLab worker unavailable or request rejected", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(response)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
