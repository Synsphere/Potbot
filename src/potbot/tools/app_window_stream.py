"""Bounded continuous observations of one already admitted app window."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable, Iterator

from potbot.domain.errors import StateMismatchError
from potbot.tools.app_understanding import AppObserver, AppUnderstanding, WindowFrame


class WindowAnalysisStream:
    """Capture at a bounded rate; analyse newest frames with persistent PixelCue.

    The existing capture owner must enforce a <=25 second call deadline and
    revoke/fence its transport on uncertain failure. No input is emitted here.
    The caller continues owning the observer and its model-session cleanup.
    """

    def __init__(
        self,
        observer: AppObserver,
        *,
        capture: Callable[[], WindowFrame],
        seconds: float = 60,
        max_frames: int = 120,
        fps: float = 2,
    ):
        if (
            any(type(v) not in (int, float) or not math.isfinite(v) for v in (seconds, fps))
            or not 0 < seconds <= 3600
            or not 0.1 <= fps <= 10
        ):
            raise ValueError("Invalid continuous observation budget")
        if type(max_frames) is not int or not 1 <= max_frames <= 10000:
            raise ValueError("Invalid continuous frame budget")
        self.observer, self.capture = observer, capture
        self.seconds, self.max_frames, self.fps = seconds, max_frames, fps
        self.dropped = 0
        self.processed = 0
        self._pending: WindowFrame | None = None
        self._lock = threading.Lock()
        self._stop, self._done = threading.Event(), threading.Event()
        self._error: Exception | None = None
        self._thread = threading.Thread(
            target=self._produce, name="potbot-window-capture", daemon=False
        )

    def _produce(self) -> None:
        deadline = time.monotonic() + self.seconds
        try:
            while not self._stop.is_set() and time.monotonic() < deadline:
                started = time.monotonic()
                frame = self.capture()
                self.observer.require_frame(frame)
                with self._lock:
                    if self._pending is not None:
                        self.dropped += 1
                    self._pending = frame
                self._stop.wait(max(0, 1 / self.fps - (time.monotonic() - started)))
        except Exception as error:
            self._error = error
        finally:
            self._done.set()

    def __enter__(self) -> WindowAnalysisStream:
        self._thread.start()
        return self

    def __iter__(self) -> Iterator[AppUnderstanding]:
        deadline = time.monotonic() + self.seconds
        while (
            not self._stop.is_set()
            and time.monotonic() < deadline
            and self.processed < self.max_frames
        ):
            if self._error is not None:
                raise StateMismatchError(
                    "Window capture stream failed; inspect its owner"
                ) from self._error
            with self._lock:
                frame, self._pending = self._pending, None
            if frame is None:
                if self._done.wait(0.05):
                    break
                continue
            view = self.observer.observe(frame)
            view.analysis["stream"]["dropped_frames"] = self.dropped
            self.processed += 1
            yield view

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=30)
        with self._lock:
            self._pending = None
        if self._thread.is_alive():
            raise StateMismatchError("Capture owner did not stop; reconcile its transport")

    def __exit__(self, *_: object) -> None:
        self.close()
