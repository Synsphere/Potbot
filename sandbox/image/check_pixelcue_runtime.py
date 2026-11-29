"""Exercise the installed worker's OCR and video protocol without model downloads."""

from __future__ import annotations

import importlib.metadata
import json
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

import av
import torch
from PIL import Image, ImageDraw, ImageFont


def invoke(root: Path, filename: str, models: list[str], frames: int = 1) -> dict:
    request = {
        "schema_version": 1,
        "operation_ref": "syn://thing/potbot-pixelcue-analysis-v1",
        "invocation_id": str(uuid4()),
        "input": {
            "type_ref": "syn://type/potbot-pixelcue-request-v1",
            "value": {"path": filename, "models": models, "max_frames": frames, "max_edge": 768},
        },
    }
    result = subprocess.run(
        ["/usr/local/libexec/potbot-pixelcue", "/models/pixelcue"],
        cwd=root,
        input=json.dumps(request).encode(),
        capture_output=True,
        check=True,
        timeout=90,
    )
    assert len(result.stdout) <= 16000
    wire = json.loads(result.stdout)
    assert wire["type_ref"] == "syn://type/potbot-pixelcue-result-v1"
    return wire["value"]


def main() -> None:
    assert importlib.metadata.version("pixelcue") == "0.9.4"
    assert torch.__version__ == "2.14.1+cpu" and torch.version.cuda is None
    fonts = sorted(Path("/usr/share/fonts/truetype").glob("liberation*/LiberationSans-Regular.ttf"))
    assert fonts
    with tempfile.TemporaryDirectory(prefix="pixelcue-build-") as temporary:
        root = Path(temporary)
        image = Image.new("RGB", (640, 160), "white")
        ImageDraw.Draw(image).text(
            (24, 45),
            "PixelCue native worker 094",
            font=ImageFont.truetype(str(fonts[0]), 36),
            fill="black",
        )
        image.save(root / "window.png")
        report = invoke(root, "window.png", ["ocr"])
        words = report["items"][0]["models"][0]
        assert words["status"] == "completed", words
        assert "PixelCue" in " ".join(item["label"] for item in words["findings"])
        with av.open(str(root / "window.mp4"), "w") as container:
            stream = container.add_stream("mpeg4", rate=4)
            stream.width, stream.height, stream.pix_fmt = 640, 160, "yuv420p"
            for _ in range(8):
                frame = av.VideoFrame.from_image(image)
                for packet in stream.encode(frame):
                    container.mux(packet)
            for packet in stream.encode():
                container.mux(packet)
        video = invoke(root, "window.mp4", ["ocr"], 2)
        assert 1 <= len(video["items"]) <= 2
        assert all(item["models"][0]["status"] == "completed" for item in video["items"])
        missing = invoke(root, "window.png", ["mobilenet"])
        assert missing["items"][0]["models"][0]["status"] != "completed"
        print(
            json.dumps(
                {
                    "profile": "potbot.pixelcue-image-build-smoke/1",
                    "image_ocr": True,
                    "video_ocr": True,
                    "missing_models_explicit": True,
                    "native_runtime_qualified": False,
                }
            )
        )


if __name__ == "__main__":
    main()
