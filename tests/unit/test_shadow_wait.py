"""Shadow evaluation against serial job traces."""

import pytest

from potbot.domain.errors import InvalidInputError
from potbot.evaluation.idle_preload import NetWait
from potbot.evaluation.model_residency import Footprint
from potbot.evaluation.shadow_wait import ShadowJob, ShadowScore, shadow_wait

PANEL = {key: Footprint(10, 100, 1) for key in "ab"}


def trace(names, gap=150):
    return [ShadowJob(i * (gap + 500), i * (gap + 500) + 500, n) for i, n in enumerate(names)]


def test_warm_repeats_do_not_earn_savings():
    jobs = trace("aaaaaaa")
    assert shadow_wait(iter(jobs), PANEL, retain_last=False) == ShadowScore(
        6, 4, 4, 1, 0, 1, 0, 100, 0
    )
    warm = shadow_wait(jobs, PANEL, retain_last=True)
    assert warm.resident_skips == 1 and warm.net_ms == 0


def test_freeze_before_next_arrival_and_count_unlabelled_work():
    jobs = trace("ababab")
    end = jobs[-1].finished_ms
    for worker in ("b", None):
        score = shadow_wait(
            [*jobs, ShadowJob(end + 5, end + 10, worker)],
            PANEL,
            retain_last=True,
            net_wait=NetWait(10),
        )
        assert score.misses == 1 and score.net_ms == -105
    hit = shadow_wait([*jobs, ShadowJob(end + 5, end + 10, "a")], PANEL, retain_last=True)
    assert hit.hits == 1 and hit.net_ms == 5


def test_partial_progress_excludes_execution_time_and_final_prediction():
    jobs = trace("abababa", 60)
    assert shadow_wait(jobs, PANEL, retain_last=False).timing_passes == 0
    assert shadow_wait(jobs, PANEL, retain_last=False, net_wait=NetWait()).net_ms == 60
    assert shadow_wait([], PANEL, retain_last=True).gaps == 0


@pytest.mark.parametrize(
    "job",
    [
        ShadowJob(-1, 1, "a"),
        ShadowJob(3, 2, None),
        ShadowJob(1, 2, "c"),
        ShadowJob(True, 2, "a"),
        ShadowJob(0, False, "a"),
    ],
)
def test_invalid_trace(job):
    with pytest.raises(InvalidInputError):
        shadow_wait([job], PANEL, retain_last=False)


def test_overlap_rejected_and_equal_timestamp_allowed():
    with pytest.raises(InvalidInputError):
        shadow_wait([ShadowJob(1, 5, "a"), ShadowJob(4, 6, None)], PANEL, retain_last=False)
    score = shadow_wait([ShadowJob(1, 5, "a"), ShadowJob(5, 6, None)], PANEL, retain_last=False)
    assert score.gaps == 1 and score.forecasts == 0
