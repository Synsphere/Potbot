"""Exercise the installed supervisor's real revalidation child on disposable PostgreSQL."""

from __future__ import annotations

import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from potbot import service
from potbot.persistence.database import migrate
from potbot.persistence.outbox import Outbox
from potbot.persistence.schema import application_migrations
from scripts import postgres_qualification_fixture
from tests.integration.test_workflow_memory_admission import rig as rig
from tests.integration.test_workflow_revalidation import TARGET
from tests.integration.test_workflow_revalidation import scenario as scenario

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        not sys.platform.startswith("linux"), reason="requires the Linux process fixture"
    ),
]

_CHILD = """
import os
import sys
from pathlib import Path
from potbot.memory import workflow_revalidation
from potbot.persistence import worker_cli
from potbot.startup import main
workflow_revalidation.native_skill_setup_token = lambda: (
    os.environ["POTBOT_REVALIDATION_TEST_TOKEN"]
    if Path(os.environ["POTBOT_REVALIDATION_TEST_READY"]).is_file() else None
)
worker_cli.resolve_postgres_dsn = lambda: os.environ["POTBOT_REVALIDATION_TEST_DSN"]
raise SystemExit(main(sys.argv[1:]))
"""


@pytest.fixture(autouse=True)
def prior_schema(monkeypatch):
    migrations = application_migrations()
    boundary = next(item for item in migrations if item.name == "workflow_revalidation_schema")
    prefix = tuple(item for item in migrations if item.version < boundary.version)
    assert prefix[-1].name == "workflow_applicability_schema"
    monkeypatch.setattr(
        postgres_qualification_fixture, "migrate", lambda dsn: migrate(dsn, migrations=prefix)
    )


def test_supervised_revalidation_resumes_after_schema_and_vault_recover(
    app_env,
    scenario,
    monkeypatch,
    tmp_path,
):
    from potbot.persistence import worker_cli

    runtime, memory, applicability, _, _, job_id, item, _ = scenario
    actor = runtime.actor
    outbox = Outbox(app_env.db)
    approval = memory.head(actor, item)
    monkeypatch.setattr(worker_cli, "resolve_postgres_dsn", lambda: app_env.db.dsn)
    scope = [
        "--workspace-id",
        str(actor.workspace_id),
        "--principal-id",
        str(actor.principal_id),
    ]
    assert worker_cli.main([*scope, "revalidate-once"]) == 2
    assert outbox.inspect(actor, job_id)["attempts"] == 0

    monkeypatch.setattr(service, "project_root", lambda: tmp_path)
    monkeypatch.setattr(service, "credential_profile", lambda: "default")
    monkeypatch.setenv("POTBOT_ADMIN_DSN", "fixture-admin-setting-must-be-dropped")
    monkeypatch.delenv("POTBOT_TEST_DSN", raising=False)
    start_child = service.subprocess.Popen
    started = []
    ready = tmp_path / "fixture-vault-ready"

    def popen(command, **options):
        if command[3] != "worker":
            return SimpleNamespace(
                pid=1,
                poll=lambda: None,
                terminate=lambda: None,
                wait=lambda **_: 0,
                stdout=(),
            )
        assert command[4:] == [*scope, "--schema", "potbot", "revalidate"]
        assert "POTBOT_ADMIN_DSN" not in options["env"]
        options["env"] = {
            **options["env"],
            "POTBOT_REVALIDATION_TEST_TOKEN": runtime.token[0],
            "POTBOT_REVALIDATION_TEST_DSN": app_env.db.dsn,
            "POTBOT_REVALIDATION_TEST_READY": str(ready),
        }
        process = start_child([command[0], "-c", _CHILD, *command[3:]], **options)
        started.append(process)
        return process

    monkeypatch.setattr(service.subprocess, "Popen", popen)
    stopped = threading.Event()
    log = service.service_home() / "supervisor.jsonl"

    def wait_for(predicate):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.05)
        raise AssertionError("Timed out waiting for the scoped service fixture")

    def saw(reason):
        if not log.exists():
            return False
        for line in log.read_text(encoding="utf8").splitlines():
            try:
                record = json.loads(line)
                if record.get("source") == "workflow-revalidation":
                    if json.loads(record["line"]).get("reason") == reason:
                        return True
            except (TypeError, ValueError):
                continue
        return False

    def exercise():
        try:
            wait_for(lambda: saw("schema_unavailable"))
            assert outbox.inspect(actor, job_id)["attempts"] == 0
            expected = tuple(
                item.version for item in application_migrations() if item.version >= 63
            )
            assert tuple(migrate(app_env.admin_dsn)) == expected
            wait_for(lambda: saw("authority_unavailable"))
            assert outbox.inspect(actor, job_id)["attempts"] == 0
            ready.touch()
            wait_for(lambda: outbox.inspect(actor, job_id)["status"] == "completed")
        finally:
            stopped.set()

    config = service.ServiceConfig(
        str(actor.workspace_id),
        str(actor.principal_id),
        str(tmp_path / "providers.json"),
        workflow_revalidation=True,
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        qualification = pool.submit(exercise)
        assert (
            service._supervise_owned(
                config, SimpleNamespace(stopped=stopped, check_stop=lambda: None)
            )
            == 0
        )
        qualification.result(timeout=25)

    assert len(started) == 1 and started[0].returncode == 0
    job = outbox.inspect(actor, job_id)
    assert job["attempts"] == 1 and job["completion_event_id"] is not None
    assert applicability.applicability(actor, item, TARGET)["status"] == "inapplicable"
    assert memory.head(actor, item) == approval
