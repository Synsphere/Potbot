"""PixelCue observations composed with an already admitted app capture/input owner.

This module neither discovers windows nor opens display/control connections.
The operator binds capture, admission and action callbacks to one exact session.
"""

from __future__ import annotations

import hashlib
import io
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any

from potbot.domain.errors import InvalidInputError, ScopeDeniedError, StateMismatchError


def _text(value: str) -> str:
    return " ".join(value.casefold().split())


@dataclass(frozen=True)
class WindowFrame:
    session_id: str
    window_id: str
    sequence: int
    captured_at: float
    image: bytes
    viewport: tuple[int, int]
    elements: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class ControlCandidate:
    name: str
    role: str
    box: tuple[float, float, float, float]  # Window-local x, y, width, height.
    evidence: str
    enabled: bool


@dataclass(frozen=True)
class AppUnderstanding:
    session_id: str
    window_id: str
    sequence: int
    captured_at: float
    pixels_sha256: str
    viewport: tuple[int, int]
    controls: tuple[ControlCandidate, ...]
    visible_text: str
    analysis: dict[str, Any]

    def find(self, name: str, *, role: str | None = None) -> ControlCandidate:
        if not isinstance(name, str) or not _text(name):
            raise InvalidInputError("Expected a visible control name")
        matches = [
            c
            for c in self.controls
            if _text(c.name) == _text(name) and (role is None or c.role == role)
        ]
        semantic = [c for c in matches if c.evidence == "semantic"]
        matches = semantic or matches
        if len(matches) != 1:
            raise StateMismatchError("Control is absent or ambiguous; inspect a fresh frame")
        if not matches[0].enabled:
            raise ScopeDeniedError("The observed control is disabled")
        return matches[0]


def _raster(frame: WindowFrame) -> tuple[Any, str]:
    Image = import_module("PIL.Image")

    if not 0 < len(frame.image) <= 2 * 1024**2:
        raise InvalidInputError("Expected one bounded window capture")
    if len(frame.viewport) != 2 or any(
        type(v) is not int or not 1 <= v <= 4096 for v in frame.viewport
    ):
        raise InvalidInputError("Invalid window coordinate space")
    with Image.open(io.BytesIO(frame.image)) as decoded:
        if not 0 < decoded.width * decoded.height <= 40_000_000:
            raise InvalidInputError("Capture exceeds its pixel bound")
        image = decoded.convert("RGB")
    digest = hashlib.sha256(str(image.size).encode() + image.tobytes()).hexdigest()
    return image, digest


def _box(value: Any, viewport: tuple[int, int]) -> tuple[float, float, float, float] | None:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 4
        or any(type(v) not in (int, float) or not math.isfinite(v) for v in value)
    ):
        return None
    x, y, width, height = value
    if (
        x < 0
        or y < 0
        or width <= 0
        or height <= 0
        or x + width > viewport[0]
        or y + height > viewport[1]
    ):
        return None
    return float(x), float(y), float(width), float(height)


def _semantic_controls(frame: WindowFrame) -> tuple[ControlCandidate, ...]:
    controls = []
    tags = {
        "button": "button",
        "a": "link",
        "input": "textbox",
        "select": "combobox",
        "textarea": "textbox",
    }
    for element in frame.elements[:120]:
        bounds = _box(element.get("box"), frame.viewport)
        name = element.get("name") or element.get("label")
        role = element.get("role") or tags.get(str(element.get("tag")), "")
        if (
            bounds is not None
            and isinstance(name, str)
            and 0 < len(name) <= 160
            and isinstance(role, str)
        ):
            controls.append(
                ControlCandidate(name, role, bounds, "semantic", element.get("disabled") is False)
            )
    return tuple(controls)


class AppObserver:
    """Persistent PixelCue session and a bounded semantic/visual control map."""

    def __init__(
        self,
        session_id: str,
        window_id: str,
        *,
        models: tuple[str, ...] | list[str] = ("ocr",),
        models_dir: str | Path | None = None,
        max_edge: int = 1280,
        max_frames: int = 300,
        max_seconds: float = 300,
    ) -> None:
        LiveAnalyser = import_module("pixelcue.live_analysis").LiveAnalyser

        if not session_id or not window_id or len(session_id) > 64 or len(window_id) > 64:
            raise InvalidInputError("Bind one exact admitted app/window")
        self.session_id, self.window_id = session_id, window_id
        self.analyser = LiveAnalyser(
            session_id + ":" + window_id,
            models=models,
            models_dir=models_dir,
            max_edge=max_edge,
            max_frames=max_frames,
            max_seconds=max_seconds,
        )

    def require_frame(self, frame: WindowFrame) -> None:
        if (frame.session_id, frame.window_id) != (self.session_id, self.window_id):
            raise ScopeDeniedError("Capture belongs to a different admitted window")

    def observe(self, frame: WindowFrame) -> AppUnderstanding:
        self.require_frame(frame)
        image, digest = _raster(frame)
        try:
            report = self.analyser.analyse(
                image, sequence=frame.sequence, captured_at=frame.captured_at
            )
        finally:
            image.close()
        item = report["items"][0]
        controls = list(_semantic_controls(frame))
        source = item["analysis"]["source"]
        width, height = source["analysis_dimensions"]
        sx, sy = frame.viewport[0] / width, frame.viewport[1] / height
        words = []
        lines = []
        for model in item["analysis"]["models"]:
            if model["name"] == "ocr" and model["status"] == "completed":
                words = model["result"]["words"][:500]
                lines = model["result"].get("lines", [])[:200]
        for line in lines:
            label = line["text"][:160]
            left, top, line_width, line_height = line["box_xywh"]
            right, bottom = left + line_width, top + line_height
            bounds = _box(
                [left * sx, top * sy, (right - left) * sx, (bottom - top) * sy], frame.viewport
            )
            if bounds is None:
                continue
            cx, cy = bounds[0] + bounds[2] / 2, bounds[1] + bounds[3] / 2
            # A semantic owner (including disabled controls) wins over OCR at that point.
            if any(
                c.box[0] <= cx <= c.box[0] + c.box[2] and c.box[1] <= cy <= c.box[1] + c.box[3]
                for c in controls
            ):
                continue
            controls.append(ControlCandidate(label, "unknown", bounds, "ocr_hypothesis", True))
        visible = " ".join(w["text"] for w in words)
        return AppUnderstanding(
            frame.session_id,
            frame.window_id,
            frame.sequence,
            frame.captured_at,
            digest,
            frame.viewport,
            tuple(controls),
            visible,
            report,
        )

    def close(self) -> None:
        self.analyser.close()


class AppInteractionWorkflow:
    """Observe -> select -> fresh-pixel check -> admitted action once -> verify.

    Trusted callbacks retain normal Cog/session admission, task effects, leases
    and supervision. A returned input acknowledgement is never called success.
    """

    def __init__(
        self,
        observer: AppObserver,
        *,
        capture: Callable[[], WindowFrame],
        act: Callable[[dict[str, Any]], Any],
        approve: Callable[[dict[str, Any]], object],
        allow_visual_pointer: bool = False,
    ):
        self.observer, self.capture, self.act, self.approve = observer, capture, act, approve
        self.allow_visual_pointer = allow_visual_pointer
        self.fenced = False

    def perform(
        self,
        understanding: AppUnderstanding,
        candidate: ControlCandidate,
        *,
        text: str | None = None,
        verify: Callable[[AppUnderstanding], bool],
    ) -> dict[str, Any]:
        if self.fenced:
            raise StateMismatchError("An earlier action is unresolved; reconcile this window")
        if candidate not in understanding.controls or not candidate.enabled:
            raise ScopeDeniedError("Target is not an enabled member of the observed frame")
        if (understanding.session_id, understanding.window_id) != (
            self.observer.session_id,
            self.observer.window_id,
        ):
            raise ScopeDeniedError("Target belongs to a different window")
        current = self.capture()
        self.observer.require_frame(current)
        image, digest = _raster(current)
        image.close()
        if (
            current.sequence <= understanding.sequence
            or not 0 <= time.monotonic() - current.captured_at <= 5
            or current.viewport != understanding.viewport
        ):
            raise StateMismatchError("Window changed; inspect again before input")
        if candidate.evidence == "semantic":
            fresh = [
                c
                for c in _semantic_controls(current)
                if c.name == candidate.name and c.role == candidate.role
            ]
            if fresh != [candidate]:
                raise StateMismatchError("Control changed; inspect again before input")
        elif digest != understanding.pixels_sha256:
            raise StateMismatchError("Window changed; inspect again before input")
        action: dict[str, Any]
        if candidate.evidence == "semantic" and candidate.role in {
            "button",
            "link",
            "textbox",
            "checkbox",
            "radio",
            "combobox",
            "option",
            "menuitem",
            "tab",
            "switch",
            "searchbox",
        }:
            action = {"op": "role.click", "role": candidate.role, "name": candidate.name}
            if text is not None:
                action = {
                    "op": "role.fill",
                    "role": candidate.role,
                    "name": candidate.name,
                    "text": text,
                }
        else:
            if not self.allow_visual_pointer or text is not None:
                raise ScopeDeniedError("Visual hypothesis requires an admitted pointer policy")
            if digest != understanding.pixels_sha256:
                raise StateMismatchError("Window changed; inspect again before input")
            x, y, w, h = candidate.box
            action = {"op": "input.pointer", "action": "click", "x": x + w / 2, "y": y + h / 2}
        from potbot.tools.xpra_browser_worker import validate_command

        action = validate_command(action)
        if self.approve(action) is not None:
            raise ScopeDeniedError("The task effect check did not approve this input")
        self.fenced = True
        try:
            acknowledgement = self.act(action)
            after = self.observer.observe(self.capture())
            verified = verify(after) is True
        except Exception:
            raise  # Never replay a possibly completed input.
        self.fenced = not verified
        return {
            "schema": "potbot.app-interaction/1",
            "status": "verified" if verified else "unverified",
            "action": action,
            "acknowledgement": acknowledgement,
            "before_sha256": understanding.pixels_sha256,
            "after_sha256": after.pixels_sha256,
            "after": after,
        }
