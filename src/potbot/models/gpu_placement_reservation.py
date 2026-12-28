"""Nonblocking Windows host-wide GPU placement reservation primitive.

Only participating processes are serialized. This is not a guarantee against
unrelated GPU activity, nor a proof that a prior model load has finished. The
caller must independently verify residency and physical resources before use.
"""

from __future__ import annotations

import ctypes
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from potbot.evaluation.routing_resources import ProbeDeferred

_NAME = r"Global\PotbotGpuPlacementReservation_v1"
_IN_PROCESS = threading.Lock()
_WAIT_OBJECT_0 = 0
_WAIT_ABANDONED = 0x80
_WAIT_TIMEOUT = 0x102


@contextmanager
def reserve_gpu_placement() -> Iterator[None]:
    """Hold across observation, load and verified placement; never wait indefinitely.

    An abandoned reservation is not usable on this attempt. All participants must
    use the same lock, and independently check no GPU load is underway. Windows
    access denial, unsupported platform and other mutex failures defer safely.
    """
    if sys.platform != "win32":
        raise ProbeDeferred("gpu_reservation_unsupported")
    if not _IN_PROCESS.acquire(blocking=False):
        raise ProbeDeferred("gpu_reservation_busy")
    handle = None
    acquired = False
    try:
        library = ctypes.WinDLL("kernel32", use_last_error=True)
        create = library.CreateMutexW
        create.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        create.restype = ctypes.c_void_p
        wait = library.WaitForSingleObject
        wait.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        wait.restype = ctypes.c_uint32
        release = library.ReleaseMutex
        release.argtypes = [ctypes.c_void_p]
        release.restype = ctypes.c_int
        close = library.CloseHandle
        close.argtypes = [ctypes.c_void_p]
        close.restype = ctypes.c_int
        handle = create(None, False, _NAME)
        if not handle:
            raise ProbeDeferred("gpu_reservation_unavailable")
        state = wait(handle, 0)
        acquired = state in (_WAIT_OBJECT_0, _WAIT_ABANDONED)
        if state == _WAIT_ABANDONED:
            raise ProbeDeferred("gpu_reservation_abandoned")
        if state == _WAIT_TIMEOUT:
            raise ProbeDeferred("gpu_reservation_busy")
        if state != _WAIT_OBJECT_0:
            raise ProbeDeferred("gpu_reservation_unavailable")
        yield
    finally:
        try:
            if handle:
                if acquired:
                    release(handle)
                close(handle)
        finally:
            _IN_PROCESS.release()
