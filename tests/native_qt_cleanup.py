"""Dispose owned Qt test surfaces on their GUI thread after worker completion.

processEvents alone does not deliver DeferredDelete outside QApplication.exec.
Do not leave live C++ widgets for a later worker-thread Python GC pass.
"""

from __future__ import annotations

import gc
from collections.abc import Iterable
from typing import Any

from PySide6.QtCore import QCoreApplication, QEvent, QThread, QThreadPool
from PySide6.QtWidgets import QApplication


def dispose_qt_widgets(widgets: Iterable[Any]) -> None:
    application = QApplication.instance()
    assert application is not None and QThread.currentThread() == application.thread()
    for widget in widgets:
        invalidate = getattr(widget, "invalidate_scope", None)
        invalidate() if invalidate else widget.close()
        for pool in widget.findChildren(QThreadPool):
            assert pool.waitForDone(6000), "Owned Qt worker did not stop before disposal"
        widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()
    gc.collect()
