"""Exercise the dispatch guard during supervised recovery on an older database."""

from uuid import uuid4

import pytest

from potbot.controller.workflow_routes import validate_workflow_dispatch
from potbot.persistence.database import migrate
from potbot.persistence.schema import application_migrations
from scripts import postgres_qualification_fixture

pytestmark = pytest.mark.postgres


@pytest.fixture(autouse=True)
def recovery_schema(monkeypatch):
    prefix = tuple(m for m in application_migrations() if m.version <= 62)
    assert prefix[-1].name == "workflow_applicability_schema"
    monkeypatch.setattr(
        postgres_qualification_fixture, "migrate", lambda dsn: migrate(dsn, migrations=prefix)
    )


def test_unrouted_dispatch_does_not_require_workflow_binding_tables(app_env):
    # A job with no model route decision must be able to reach its original
    # authorization checks even while the supervisor waits for migration 63.
    with app_env.db.transaction(app_env.context) as conn:
        assert (
            conn.execute("SELECT to_regclass('workflow_route_bindings') AS binding").fetchone()[
                "binding"
            ]
            is None
        )
        validate_workflow_dispatch(app_env.db, app_env.context, conn, uuid4(), None)
        assert conn.execute("SELECT 1 AS ok").fetchone()["ok"] == 1
