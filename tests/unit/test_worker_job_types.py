"""Queue selection does not construct or authorize any native execution."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from potbot.api.jobs_cli import _parser
from potbot.controller.job_runner import HostedJobRunner
from potbot.domain.auth import WorkspaceContext
from potbot.domain.errors import InvalidInputError
from potbot.domain.jobs import CHECK_JOB, COG_JOB


class IdleQueue:
    def __init__(self):
        self.selections = []

    def claim(self, context, worker_id, *, kinds, lease_seconds):
        self.selections.append(kinds)
        assert lease_seconds == 45
        return None


@pytest.mark.parametrize("native", [False, True])
def test_default_retains_the_existing_configured_handlers(native):
    queue = IdleQueue()
    runner = HostedJobRunner(queue, object(), native_cogs=SimpleNamespace() if native else None)
    assert runner.run_once(WorkspaceContext(uuid4(), uuid4()), "queue-probe") is None
    assert queue.selections == [("model.generate", CHECK_JOB) + ((COG_JOB,) if native else ())]


def test_native_companion_selects_only_cog_leases():
    queue = IdleQueue()
    runner = HostedJobRunner(queue, object(), native_cogs=SimpleNamespace(), job_types=(COG_JOB,))
    assert runner.run_once(WorkspaceContext(uuid4(), uuid4()), "native-only") is None
    assert queue.selections == [(COG_JOB,)]


@pytest.mark.parametrize(
    "selection",
    [(), (COG_JOB, COG_JOB), ("unknown",), (1,), [COG_JOB]],
)
def test_invalid_selections_fail_before_any_claim(selection):
    queue = IdleQueue()
    with pytest.raises(InvalidInputError):
        HostedJobRunner(queue, object(), native_cogs=SimpleNamespace(), job_types=selection)
    assert queue.selections == []


def test_filter_cannot_enable_an_unconfigured_native_handler():
    queue = IdleQueue()
    with pytest.raises(InvalidInputError):
        HostedJobRunner(queue, object(), job_types=(COG_JOB,))
    assert queue.selections == []


def test_lost_native_configuration_fences_the_next_claim():
    queue = IdleQueue()
    runner = HostedJobRunner(queue, object(), native_cogs=SimpleNamespace(), job_types=(COG_JOB,))
    runner.native_cogs = None
    with pytest.raises(InvalidInputError):
        runner.run_once(WorkspaceContext(uuid4(), uuid4()), "native-only")
    assert queue.selections == []


@pytest.mark.parametrize("selection", [[], [COG_JOB], [COG_JOB, CHECK_JOB]])
def test_worker_cli_parses_explicit_job_types_without_credentials(selection):
    arguments = [
        "worker",
        "--provider-policy",
        "closed.json",
        "--workspace-id",
        str(uuid4()),
        "--principal-id",
        str(uuid4()),
    ]
    for kind in selection:
        arguments += ["--job-type", kind]
    parsed = _parser().parse_args(arguments)
    assert parsed.job_type == (selection or None)
