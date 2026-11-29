"""Real PostgreSQL lease routing only; no native identity, grant or execution."""

from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from potbot.controller.job_runner import HostedJobRunner
from potbot.controller.jobs import JobService
from potbot.domain.jobs import COG_JOB
from potbot.tools.pixelcue_worker import OPERATION, REQUEST
from tests.integration.test_jobs import request

pytestmark = pytest.mark.postgres


def test_native_filter_leaves_the_earlier_hosted_job_queued(app_env):
    service = JobService(app_env.db)
    payload = request(app_env)
    hosted = service.submit(app_env.context, payload, "hosted-first")
    native = service.submit(
        app_env.context,
        {
            "job_type": COG_JOB,
            "episode_id": payload["episode_id"],
            "selected_models": [],
            "input": {
                "agent_id": str(uuid4()),
                "repository_state_id": str(uuid4()),
                "operation_ref": OPERATION,
                "profile_sha256": "a" * 64,
                "type_ref": REQUEST,
                "value": {"path": "page.jpg", "models": [], "max_frames": 1, "max_edge": 64},
            },
        },
        "native-second",
    )

    class ClaimProbe(JobService):
        observed = None

        def claim(self, *args, **kwargs):
            self.observed = super().claim(*args, **kwargs)
            # Stop at the actual SQL lease boundary; no dispatcher is invoked.
            return None

    probe = ClaimProbe(app_env.db)
    runner = HostedJobRunner(probe, object(), native_cogs=SimpleNamespace(), job_types=(COG_JOB,))
    assert runner.run_once(app_env.context, "native-only-probe") is None
    assert probe.observed is not None
    assert probe.observed.job_id == UUID(native["id"])
    assert probe.observed.job_type == COG_JOB
    assert service.inspect(app_env.context, UUID(hosted["id"]))["state"] == "queued"
    service.finish(app_env.context, probe.observed, "failed", error_code="invalid_input")
