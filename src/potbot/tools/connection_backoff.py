"""Bounded retry for local startup and explicitly read-only readiness probes.

Never apply this to a dispatched command or a lifetime accounting stream.
Each new attempt must own a fresh, uncommitted connection.
"""

from __future__ import annotations

import errno
import random
import time
from collections.abc import Callable

_TRANSIENT = frozenset(
    {
        errno.EAGAIN,
        errno.EINTR,
        errno.EBUSY,
        errno.ECONNREFUSED,
        errno.ECONNRESET,
        errno.ENOENT,
        errno.ETIMEDOUT,
        errno.ENOBUFS,
        errno.ENOMEM,
    }
)


def transient_connection_error(error: BaseException) -> bool:
    """No authorization, malformed protocol, or lost accounting retries."""
    return isinstance(error, TimeoutError) or (
        isinstance(error, OSError) and error.errno in _TRANSIENT
    )


def retry_before_dispatch[T](
    attempt: Callable[[float], T],
    *,
    budget: float,
    attempts: int = 8,
    retryable: Callable[[BaseException], bool] = transient_connection_error,
) -> T:
    """Retry only a documented pre-dispatch/read-only attempt.

    Supply the absolute remaining budget to the attempt. A successful result
    is returned once; exceptions not explicitly classified as transient are
    propagated unchanged. A timed-out dispatched operation must not enter here.
    """
    if not 0 < budget <= 120 or not 1 <= attempts <= 16:
        raise ValueError("invalid local connection retry bounds")
    deadline = time.monotonic() + budget
    delay = 0.05
    for index in range(attempts):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("local connection startup deadline")
        try:
            return attempt(remaining)
        except Exception as error:
            remaining = deadline - time.monotonic()
            if not retryable(error) or index + 1 == attempts or remaining <= 0:
                raise
            # Jitter prevents simultaneous systemd-activated workers retrying
            # in lockstep, particularly when WSL is under disk pressure.
            time.sleep(min(remaining, delay * random.uniform(0.8, 1.2)))
            delay = min(delay * 2, 2.0)
    raise AssertionError("unreachable")
