#!/usr/bin/python3 -I
"""RasterMoves native worker: bounded catalogue and source-bound image/video upscales."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sys
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID

EXECUTABLE = "/usr/local/libexec/potbot-rastermoves"
OPERATION = "syn://thing/potbot-rastermoves-v1"
REQUEST = "syn://type/potbot-rastermoves-request-v1"
RESULT = "syn://type/potbot-rastermoves-result-v1"
ACTIONS = ("models", "upscale_image", "upscale_video")
WIRE_LIMIT = 16_000
MAX_BYTES = 256 * 1024**2
MAX_PIXELS = 64_000_000


def relative_path(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 512
        or any(ord(c) < 32 for c in value)
        or "\\" in value
        or ":" in value
        or any(p in {"", ".", ".."} for p in value.split("/"))
    ):
        raise ValueError("RasterMoves needs a relative physical path")
    return value


def validate_request(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("action") not in ACTIONS:
        raise ValueError("Unknown RasterMoves action")
    if type(value.get("allow_downloads", True)) is not bool:
        raise ValueError("allow_downloads must be boolean")
    if value["action"] == "models":
        if set(value) - {"action", "query", "allow_downloads"}:
            raise ValueError("Unexpected catalogue fields")
        if not isinstance(value.get("query", ""), str) or len(value.get("query", "")) > 120:
            raise ValueError("Invalid catalogue query")
        return value
    if not {"action", "path", "output", "model"} <= set(value) or set(value) - {
        "action",
        "path",
        "output",
        "model",
        "scale",
        "tile",
        "device",
        "alpha",
        "allow_downloads",
    }:
        raise ValueError("Unexpected upscale fields")
    relative_path(value["path"])
    relative_path(value["output"])
    model = value["model"]
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", model):
        raise ValueError("Select a RasterMoves model ID, not a URL or executable")
    if type(value.get("scale", 2)) is not int or not 1 <= value.get("scale", 2) <= 4:
        raise ValueError("Scale must be an integer from one to four")
    if type(value.get("tile", 256)) is not int or not 64 <= value.get("tile", 256) <= 512:
        raise ValueError("Tile must be 64..512")
    if value.get("device", "auto") not in ("auto", "cpu", "cuda"):
        raise ValueError("Unsupported device")
    if value.get("alpha", "lanczos") not in ("lanczos", "model"):
        raise ValueError("Unsupported alpha method")
    suffix = Path(value["output"]).suffix.lower()
    if suffix not in ((".png",) if value["action"] == "upscale_image" else (".mkv", ".mp4")):
        raise ValueError("Use PNG for images or MKV/MP4 for video")
    return value


def confined(home: Path, relative: str, *, output: bool = False) -> Path:
    relative_path(relative)
    root = home.resolve(strict=True)
    selected = root
    for part in PurePosixPath(relative).parts:
        selected = selected / part
        if selected.is_symlink() or (hasattr(selected, "is_junction") and selected.is_junction()):
            raise ValueError("RasterMoves paths may not follow links")
    if not selected.resolve().is_relative_to(root):
        raise ValueError("RasterMoves path escaped admitted home")
    if output:
        if selected.exists() or not selected.parent.is_dir():
            raise ValueError("Output must be new, in an existing physical directory")
    elif not selected.is_file() or selected.stat().st_size > MAX_BYTES:
        raise ValueError("Input must be a file within 256 MiB")
    return selected


def sha256(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024**2):
            result.update(block)
    return result.hexdigest()


@contextlib.contextmanager
def environment(values: dict[str, str]) -> Iterator[None]:
    previous = {key: os.environ.get(key) for key in values}
    try:
        os.environ.update(values)
        yield
    finally:
        for key, original in previous.items():
            if original is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = original


def _dimensions(width: int, height: int, scale: int) -> None:
    if width <= 0 or height <= 0 or width * height > 4_000_000:
        raise ValueError("Source exceeds the four-megapixel input allowance")
    if width * height * scale**2 > MAX_PIXELS:
        raise ValueError("Output exceeds 64 megapixels")


def video_info(path: Path, *, scale: int = 1, output: bool = False) -> dict[str, Any]:
    times: list[str] = []
    with import_module("av").open(str(path)) as reader:
        stream = next(iter(reader.streams.video), None)
        if stream is None:
            raise ValueError("Source has no video")
        if output:
            if not 0 < stream.width * stream.height <= MAX_PIXELS:
                raise ValueError("Encoded video exceeds output allowance")
        else:
            _dimensions(stream.width, stream.height, scale)
        first = None
        for frame in reader.decode(stream):
            if frame.pts is None:
                raise ValueError("Video needs presentation timestamps")
            moment = frame.pts * frame.time_base
            if first is None:
                first = moment
            if moment - first > 30 or len(times) >= 1800:
                raise ValueError("Video exceeds thirty seconds or 1800 frames")
            times.append(str(moment))
        if not times:
            raise ValueError("Video has no frames")
        return {
            "timestamps": times,
            "frames": len(times),
            "width": stream.width,
            "height": stream.height,
            "audio_streams": len(reader.streams.audio),
            "source_time_base": str(stream.time_base),
        }


def _run(value: dict[str, Any], *, home: Path, models_dir: Path) -> dict[str, Any]:
    native = import_module("rastermoves")
    result: dict[str, Any] = {
        "schema": "potbot.rastermoves/1",
        "rastermoves_version": native.__version__,
        "action": value["action"],
        "source": None,
        "output": None,
        "models": [],
        "models_truncated": False,
        "report": {},
    }
    if value["action"] == "models":
        matches = native.Registry(models_dir, external_plugins=False).search(value.get("query", ""))
        result["models"] = [
            {"id": m.id, "name": m.name[:160], "scale": m.scale, "license": m.license[:256]}
            for m in matches[:20]
        ]
        result["models_truncated"] = len(matches) > 20
        result["report"] = {"total_matches": len(matches), "catalogue_sync": False}
        return result
    source = confined(home, value["path"])
    output = confined(home, value["output"], output=True)
    report_path = output.with_suffix(output.suffix + ".json")
    confined(home, report_path.relative_to(home).as_posix(), output=True)
    confined(home, (value["output"] + ".lock"), output=True)
    if source == output:
        raise ValueError("Input and output must differ")
    source_hash = sha256(source)
    scale = value.get("scale", 2)
    video = value["action"] == "upscale_video"
    if video:
        before_video = video_info(source, scale=scale)
    else:
        with import_module("PIL.Image").open(source) as image:
            if getattr(image, "n_frames", 1) != 1:
                raise ValueError("Animated images need the video route")
            _dimensions(image.size[0], image.size[1], scale)
    options = {
        "scale": scale,
        "tile": value.get("tile", 256),
        "alpha": value.get("alpha", "lanczos"),
        "max_output_mp": 64,
    }
    with native.Upscaler(
        value["model"],
        cache_dir=models_dir,
        offline=not value.get("allow_downloads", True),
        device=value.get("device", "auto"),
        external_plugins=False,
    ) as session:
        if video:

            def frame_limit(count: int, total: int) -> None:
                if count > 1800:
                    raise ValueError("Video exceeds its admitted frame budget")

            import_module("rastermoves.video").upscale_video(
                source, output, session, overwrite=False, on_frame=frame_limit, **options
            )
            after_video = video_info(output, output=True)
            from fractions import Fraction

            tolerance = float(Fraction(after_video["source_time_base"])) / 2
            before_times, after_times = before_video["timestamps"], after_video["timestamps"]
            skew = max(
                (
                    abs(float(Fraction(a) - Fraction(b)))
                    for a, b in zip(before_times, after_times, strict=False)
                ),
                default=0,
            )
            if (
                len(before_times) != len(after_times)
                or skew > tolerance + 1e-9
                or before_video["audio_streams"] != after_video["audio_streams"]
            ):
                raise ValueError("Video clock or audio coverage changed; inspect retained output")
            result["report"] = {
                "model_id": session.spec.id,
                "license": session.spec.license,
                "weight_sha256": sha256(session.weight_path),
                "frames": before_video["frames"],
                "timestamps_verified": True,
                "maximum_timestamp_skew_seconds": skew,
                "timestamp_tolerance_seconds": tolerance,
                "source_time_base": before_video["source_time_base"],
                "audio_streams": before_video["audio_streams"],
                "input_size": [before_video["width"], before_video["height"]],
                "output_size": [after_video["width"], after_video["height"]],
            }
        else:
            session.upscale_file(source, output, overwrite=False, report=True, **options)
            result["report"] = json.loads(report_path.read_text(encoding="utf-8"))
    if sha256(source) != source_hash:
        raise ValueError("Source changed during upscaling; retain output for inspection")
    # Full native evidence stays beside the output. Keep the typed message bounded.
    provenance = result["report"]
    result["report"] = {
        key: provenance[key]
        for key in (
            "model_id",
            "weight_sha256",
            "license",
            "model_license",
            "backend",
            "device",
            "precision",
            "input_size",
            "output_size",
            "frames",
            "source_time_base",
            "audio_streams",
            "timestamps_verified",
            "maximum_timestamp_skew_seconds",
            "timestamp_tolerance_seconds",
        )
        if key in provenance
    }
    result["report"]["allow_downloads"] = value.get("allow_downloads", True)
    result["source"] = {"path": value["path"], "sha256": source_hash}
    result["output"] = {
        "path": value["output"],
        "sha256": sha256(output),
        "report_path": report_path.relative_to(home).as_posix(),
    }
    if video:
        # Persist verified video provenance without overwriting.
        with report_path.open("x", encoding="utf-8") as report_file:
            json.dump(provenance, report_file, allow_nan=False)
    return result


def execute_request(value: dict[str, Any], *, home: Path, models_dir: Path) -> dict[str, Any]:
    from potbot.tools.temporary import TemporaryDirectory

    value = validate_request(value)
    home = home.resolve(strict=True)
    # Operator-selected cache lives beneath the owning project's ignored models/.
    with TemporaryDirectory(prefix="rastermoves-", dir=home) as scratch:
        env = {
            "RASTERMOVES_CACHE": str(models_dir),
            "HF_HOME": str(models_dir / "huggingface"),
            "TORCH_HOME": str(models_dir / "torch"),
            "XDG_CACHE_HOME": str(models_dir / "cache"),
            "TEMP": scratch,
            "TMP": scratch,
            "TMPDIR": scratch,
            "VIBEFLOW_MOVES": "0",
            "VIBEFLOW_AUTOSTART": "0",
            "RASTERMOVES_TRAY_AUTOSTART": "0",
        }
        with environment(env), contextlib.redirect_stdout(sys.stderr):
            return _run(value, home=home, models_dir=models_dir)


def encode_result(value: dict[str, Any]) -> bytes:
    raw = json.dumps(
        {"schema_version": 1, "type_ref": RESULT, "value": value},
        separators=(",", ":"),
        allow_nan=False,
    ).encode()
    if len(raw) > WIRE_LIMIT:
        raise ValueError("RasterMoves result exceeds wire limit")
    return raw


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate RasterMoves request key")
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
            raise ValueError("RasterMoves requires its installed model mount")
        raw = sys.stdin.buffer.read(WIRE_LIMIT + 1)
        if len(raw) > WIRE_LIMIT:
            raise ValueError("RasterMoves request exceeds bound")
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
            raise ValueError("RasterMoves received a different typed invocation")
        value = execute_request(wire["input"]["value"], home=Path.cwd(), models_dir=Path(models))
        response = encode_result(value)
    except Exception:
        print("RasterMoves worker unavailable or request rejected", file=sys.stderr)
        return 2
    sys.stdout.buffer.write(response)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
