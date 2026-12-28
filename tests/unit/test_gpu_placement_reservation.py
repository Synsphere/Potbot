"""Real mutex contention, with no GPU access or runner changes."""

import subprocess
import sys

import pytest

from potbot.evaluation.routing_resources import ProbeDeferred
from potbot.models.gpu_placement_reservation import reserve_gpu_placement

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows global mutex")


def test_no_reentrant_acquisition():
    with reserve_gpu_placement():
        with pytest.raises(ProbeDeferred, match="gpu_reservation_busy"), reserve_gpu_placement():
            pytest.fail("Second holder entered")
    with reserve_gpu_placement():
        pass


def test_cross_process_collision_and_release():
    child_code = """
from potbot.models.gpu_placement_reservation import reserve_gpu_placement
from potbot.evaluation.routing_resources import ProbeDeferred
try:
    with reserve_gpu_placement():
        print('acquired')
except ProbeDeferred as error:
    print(str(error))
"""

    def child():
        return subprocess.run(
            [sys.executable, "-B", "-c", child_code],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout.strip()

    with reserve_gpu_placement():
        assert child() == "gpu_reservation_busy"
    assert child() == "acquired"


def test_exception_releases_reservation():
    with pytest.raises(RuntimeError), reserve_gpu_placement():
        raise RuntimeError("mock load failure")
    with reserve_gpu_placement():
        pass
