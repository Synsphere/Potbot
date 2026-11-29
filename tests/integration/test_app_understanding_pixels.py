"""Actual retained window captures and OCR; not an installed app/operator test."""

from __future__ import annotations

import io
import os
import time
from pathlib import Path

import pytest

if os.environ.get("POTBOT_TEST_APP_PIXELS") != "1":
    pytest.skip(
        "Opt in to the separately installed PixelCue/Tesseract capture lane",
        allow_module_level=True,
    )

from PIL import Image

from potbot.tools.app_understanding import AppObserver, WindowFrame


@pytest.mark.parametrize("kind", ["canvas", "scaled", "native"])
def test_actual_window_ocr_maps_to_its_logical_viewport(kind):
    root = Path(__file__).resolve().parents[2]
    path = (
        root
        / "docs/images"
        / ("app-understanding-native.png" if kind == "native" else "app-understanding-canvas.jpg")
    )
    raw = path.read_bytes()
    viewport = (640, 360) if kind == "native" else (1280, 800)
    if kind == "scaled":
        with Image.open(io.BytesIO(raw)) as image:
            scaled = image.resize((640, 400))
            encoded = io.BytesIO()
            scaled.save(encoded, format="PNG")
            scaled.close()
            raw = encoded.getvalue()
    observer = AppObserver("fixture", kind)
    try:
        view = observer.observe(WindowFrame("fixture", kind, 0, time.monotonic(), raw, viewport))
        target = view.find("Activate" if kind == "native" else "Launch")
        x, y, width, height = target.box
        cx, cy = x + width / 2, y + height / 2
        assert target.evidence == "ocr_hypothesis"
        if kind == "native":
            assert 180 <= cx <= 460 and 125 <= cy <= 215
        else:
            assert 350 <= cx <= 650 and 310 <= cy <= 412
        assert view.analysis["status"] == "completed"
    finally:
        observer.close()
