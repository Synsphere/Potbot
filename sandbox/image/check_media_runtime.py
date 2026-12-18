"""Actual stdio worker acceptance in the immutable media image (not host acceptance)."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import struct
import subprocess
import wave
from pathlib import Path
from uuid import uuid4

import av
from PIL import Image, ImageDraw, ImageFont

from potbot.tools.temporary import TemporaryDirectory

GRAPH = "CAg6kQIKgwEKBWlucHV0CgNyb2kKBnNjYWxlcxIGb3V0cHV0IgZSZXNpemUqEgoEbW9kZSIHbmVhcmVzdKABAyovCh5jb29yZGluYXRlX3RyYW5zZm9ybWF0aW9uX21vZGUiCmFzeW1tZXRyaWOgAQMqGAoMbmVhcmVzdF9tb2RlIgVmbG9vcqABAxITcG90Ym90LXN5bnRoZXRpYy0yeCoeCAQQAUIGc2NhbGVzShAAAIA/AACAPwAAAEAAAABAKgsIABABQgNyb2lKAFohCgVpbnB1dBIYChYIARISCgIIAQoCCAMKAxIBaAoDEgF3YiQKBm91dHB1dBIaChgIARIUCgIIAQoCCAMKBBICb2gKBBICb3dCAhAN"


def invoke(tool: str, value: dict, home: Path) -> dict:
    prefix = "potbot-rastermoves" if tool == "rastermoves" else f"potbot-{tool}-analysis"
    wire = {
        "schema_version": 1,
        "operation_ref": f"syn://thing/{prefix}-v1",
        "input": {"type_ref": f"syn://type/potbot-{tool}-request-v1", "value": value},
        "invocation_id": str(uuid4()),
    }
    done = subprocess.run(
        [f"/usr/local/libexec/potbot-{tool}", f"/var/ai/models/{tool}"],
        input=json.dumps(wire).encode(),
        capture_output=True,
        cwd=home,
        timeout=300,
        check=False,
        env={
            **os.environ,
            "TEMP": str(home),
            "TMP": str(home),
            "TMPDIR": str(home),
            "NUMBA_CACHE_DIR": str(home / "numba"),
            "MPLCONFIGDIR": str(home / "matplotlib"),
            "HF_HUB_OFFLINE": "1",
            "TRANSFORMERS_OFFLINE": "1",
        },
    )
    if done.returncode:
        raise RuntimeError(
            f"{tool} worker failed ({done.returncode}): {done.stderr.decode(errors='replace')[-4000:]}"
        )
    response = json.loads(done.stdout)
    assert response["type_ref"] == f"syn://type/potbot-{tool}-result-v1"
    assert len(done.stdout) <= 16_000
    return response["value"]


def main() -> None:
    with TemporaryDirectory(dir=Path("/home/.tmp"), prefix="media-build-") as name:
        home = Path(name)
        with wave.open(str(home / "tone.wav"), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(48000)
            audio.writeframes(
                b"".join(
                    struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * n / 48000)))
                    for n in range(96000)
                )
            )
        audio_results = {}
        for profile in ("metadata", "sonic", "pitch"):
            result = invoke(
                "stemlab", {"path": "tone.wav", "profile": profile, "allow_downloads": False}, home
            )
            assert result["stemlab_version"] == "1.18.1"
            assert result["audio"]["duration_seconds"] == 2
            if profile == "pitch":
                assert result["summary"]["status"] == "completed", result
                assert result["summary"]["completed_count"] == 1
            audio_results[profile] = True
        image = Image.new("RGBA", (640, 160), "white")
        fonts = sorted(
            Path("/usr/share/fonts/truetype").glob("liberation*/LiberationSans-Regular.ttf")
        )
        assert fonts
        ImageDraw.Draw(image).text(
            (24, 45),
            "MEDIA TOOL ACCEPTANCE",
            fill="black",
            font=ImageFont.truetype(str(fonts[0]), 32),
        )
        image.save(home / "source.png")
        analysis = invoke(
            "pixelcue",
            {
                "path": "source.png",
                "models": ["ocr"],
                "max_frames": 1,
                "max_edge": 768,
                "allow_downloads": False,
            },
            home,
        )
        assert analysis["pixelcue_version"] == "0.11.0"
        ocr = analysis["items"][0]["models"][0]
        assert ocr["status"] == "completed", analysis
        assert "MEDIA" in " ".join(x["label"] for x in ocr["findings"])
        cache = Path("/var/ai/models/rastermoves")
        (cache / "weights").mkdir(parents=True, exist_ok=True)
        (cache / "imported-models").mkdir(exist_ok=True)
        blob = base64.b64decode(GRAPH)
        checksum = hashlib.sha256(blob).hexdigest()
        (cache / "weights" / (checksum + ".onnx")).write_bytes(blob)
        (cache / "imported-models" / "potbot-synthetic-2x.json").write_text(
            json.dumps(
                {
                    "id": "potbot-synthetic-2x",
                    "name": "CC0 diagnostic Resize graph",
                    "scale": 2,
                    "license": "CC0-1.0",
                    "resources": [
                        {
                            "format": "onnx",
                            "urls": [],
                            "sha256": checksum,
                            "size": len(blob),
                            "backend": "onnx",
                        }
                    ],
                }
            )
        )
        models = invoke("rastermoves", {"action": "models", "query": "potbot-synthetic"}, home)
        assert models["models"][0]["id"] == "potbot-synthetic-2x"
        upscaled = invoke(
            "rastermoves",
            {
                "action": "upscale_image",
                "path": "source.png",
                "output": "output.png",
                "model": "potbot-synthetic-2x",
                "device": "cpu",
                "allow_downloads": False,
            },
            home,
        )
        assert upscaled["rastermoves_version"] == "0.8.0"
        with Image.open(home / "output.png") as enlarged:
            assert enlarged.size == (1280, 320) and enlarged.mode == "RGBA"
        with av.open(str(home / "source.mp4"), "w") as container:
            stream = container.add_stream("libx264", rate=60)
            stream.width, stream.height = 64, 48
            for n in range(12):
                frame = av.VideoFrame.from_image(Image.new("RGB", (64, 48), (n * 20, 40, 80)))
                frame.pts = n
                for packet in stream.encode(frame):
                    container.mux(packet)
            for packet in stream.encode():
                container.mux(packet)
        video = invoke(
            "rastermoves",
            {
                "action": "upscale_video",
                "path": "source.mp4",
                "output": "output.mp4",
                "model": "potbot-synthetic-2x",
                "device": "cpu",
                "allow_downloads": False,
            },
            home,
        )
        assert video["report"]["frames"] == 12 and video["report"]["timestamps_verified"]
        print(
            json.dumps(
                {
                    "schema": "potbot.media-image-build-smoke/1",
                    "stemlab": audio_results,
                    "pixelcue_ocr": True,
                    "rastermoves_models": True,
                    "rastermoves_rgba": True,
                    "rastermoves_video_clock": True,
                    "model_staging": "/var/ai/models",
                    "native_runtime_qualified": False,
                },
                sort_keys=True,
            )
        )


if __name__ == "__main__":
    main()
