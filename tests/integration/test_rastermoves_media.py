"""Real released RasterMoves/ONNX/PyAV acceptance with an authored CC0 fixture.

Optional worker dependencies are intentionally absent from Potbot's controller.
Run this suite in the qualified worker environment, not by faking RasterMoves.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
from fractions import Fraction
from pathlib import Path

import pytest

native = pytest.importorskip("rastermoves")
np = pytest.importorskip("numpy")
av = pytest.importorskip("av")
pytest.importorskip("onnxruntime")
Image = pytest.importorskip("PIL.Image")

from potbot.tools import rastermoves_worker as worker  # noqa: E402
from potbot.tools.temporary import TemporaryDirectory  # noqa: E402


@pytest.fixture
def synthetic_model(tmp_path):
    # Exercise write/read/atomic rename/cleanup with this exact worker runtime.
    with TemporaryDirectory(dir=tmp_path, prefix="preflight-") as scratch:
        from pathlib import Path

        probe = Path(scratch) / "write"
        probe.write_bytes(b"probe")
        assert probe.read_bytes() == b"probe"
        probe.rename(probe.with_name("renamed"))
    assert not Path(scratch).exists()
    cache = tmp_path / "models"
    (cache / "weights").mkdir(parents=True)
    (cache / "imported-models").mkdir()
    # Authored CC0 ONNX Resize graph: opset 13, IR 8; no pretrained weights.
    blob = base64.b64decode(
        "CAg6kQIKgwEKBWlucHV0CgNyb2kKBnNjYWxlcxIGb3V0cHV0IgZSZXNpemUqEgoEbW9kZSIHbmVhcmVzdKABAyovCh5jb29yZGluYXRlX3RyYW5zZm9ybWF0aW9uX21vZGUiCmFzeW1tZXRyaWOgAQMqGAoMbmVhcmVzdF9tb2RlIgVmbG9vcqABAxITcG90Ym90LXN5bnRoZXRpYy0yeCoeCAQQAUIGc2NhbGVzShAAAIA/AACAPwAAAEAAAABAKgsIABABQgNyb2lKAFohCgVpbnB1dBIYChYIARISCgIIAQoCCAMKAxIBaAoDEgF3YiQKBm91dHB1dBIaChgIARIUCgIIAQoCCAMKBBICb2gKBBICb3dCAhAN"
    )
    digest = hashlib.sha256(blob).hexdigest()
    (cache / "weights" / (digest + ".onnx")).write_bytes(blob)
    manifest = {
        "id": "potbot-synthetic-2x",
        "name": "Authored nearest-neighbour fixture",
        "scale": 2,
        "license": "CC0-1.0",
        "architecture": "onnx-resize",
        "resources": [
            {"format": "onnx", "urls": [], "sha256": digest, "size": len(blob), "backend": "onnx"}
        ],
    }
    (cache / "imported-models" / "potbot-synthetic-2x.json").write_text(json.dumps(manifest))
    return cache, digest


def retain(tmp_path, names):
    destination = os.environ.get("POTBOT_RASTERMOVES_EVIDENCE_DIR")
    if destination:
        folder = Path(destination)
        folder.mkdir(parents=True, exist_ok=True)
        for name in names:
            shutil.copyfile(tmp_path / name, folder / name)


def test_real_rgba_upscale_receipt_and_no_overwrite(tmp_path, synthetic_model):
    cache, digest = synthetic_model
    x, y = np.meshgrid(np.arange(128), np.arange(96))
    pixels = np.stack(
        [(x % 32 < 16) * 255, (y % 32 < 16) * 200, np.full_like(x, 80), (x * 2)], axis=-1
    ).astype(np.uint8)
    Image.fromarray(pixels).save(tmp_path / "source.png")
    value = {
        "action": "upscale_image",
        "path": "source.png",
        "output": "output.png",
        "model": "potbot-synthetic-2x",
        "scale": 2,
        "device": "cpu",
        "allow_downloads": False,
    }
    result = worker.execute_request(value, home=tmp_path, models_dir=cache)
    assert result["rastermoves_version"] == "0.8.0"
    assert result["report"]["weight_sha256"] == digest
    with (
        Image.open(tmp_path / "source.png") as source,
        Image.open(tmp_path / "output.png") as output,
    ):
        assert output.size == (256, 192) and output.mode == "RGBA"
        expected = source.getchannel("A").resize(output.size, Image.Resampling.LANCZOS)
        np.testing.assert_array_equal(np.asarray(output.getchannel("A")), np.asarray(expected))
    source_hash, output_hash = result["source"]["sha256"], result["output"]["sha256"]
    with pytest.raises(ValueError):
        worker.execute_request(value, home=tmp_path, models_dir=cache)
    assert worker.sha256(tmp_path / "source.png") == source_hash
    assert worker.sha256(tmp_path / "output.png") == output_hash
    (tmp_path / "native-image-receipt.json").write_text(json.dumps(result, indent=2))
    retain(tmp_path, ["source.png", "output.png", "output.png.json", "native-image-receipt.json"])


def test_real_video_preserves_clock_and_audio_packets(tmp_path, synthetic_model):
    cache, _ = synthetic_model
    source = tmp_path / "source.mp4"
    with av.open(str(source), "w") as output:
        video = output.add_stream("libx264", rate=60)
        video.width, video.height = 160, 90
        video.codec_context.time_base = Fraction(1, 600)
        video.options = {"tune": "zerolatency"}
        audio = output.add_stream("aac", rate=48000)
        tone = av.AudioFrame(format="fltp", layout="stereo", samples=96000)
        tone.sample_rate, tone.pts = 48000, 0
        for plane in tone.planes:
            plane.update(bytes(plane.buffer_size))
        output.mux(audio.encode(tone))
        output.mux(audio.encode(None))
        for index in range(120):
            frame = av.VideoFrame.from_image(Image.new("RGB", (160, 90), (index * 2, 40, 80)))
            frame.pts, frame.time_base = index * 10, Fraction(1, 600)
            output.mux(video.encode(frame))
        output.mux(video.encode(None))
    result = worker.execute_request(
        {
            "action": "upscale_video",
            "path": "source.mp4",
            "output": "output.mp4",
            "model": "potbot-synthetic-2x",
            "scale": 2,
            "device": "cpu",
            "allow_downloads": False,
        },
        home=tmp_path,
        models_dir=cache,
    )
    assert result["report"]["frames"] == 120
    assert result["report"]["timestamps_verified"] is True
    assert result["report"]["output_size"] == [320, 180]

    def packets(path):
        with av.open(str(path)) as reader:
            return [
                (packet.pts * packet.time_base, bytes(packet))
                for packet in reader.demux(audio=0)
                if packet.size
            ]

    assert packets(source) == packets(tmp_path / "output.mp4")
    with av.open(str(tmp_path / "output.mp4")) as reader:
        assert reader.streams.video[0].average_rate == 60
        frames = list(reader.decode(video=0))
        assert len({f.to_ndarray().tobytes() for f in frames}) == 120
    (tmp_path / "native-video-receipt.json").write_text(json.dumps(result, indent=2))
    retain(tmp_path, ["source.mp4", "output.mp4", "output.mp4.json", "native-video-receipt.json"])
