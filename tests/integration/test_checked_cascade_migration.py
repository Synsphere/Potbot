"""Real PostgreSQL migration of an already-applied cascade ledger."""

import pytest

from potbot.persistence.database import admin_connection, migrate
from potbot.persistence.schema import application_migrations

pytestmark = pytest.mark.postgres


def test_forward_upgrade_replaces_guards_without_editing_prior_ledger(app_env):
    revisions = application_migrations()
    prefix = tuple(m for m in revisions if m.version <= 73)
    schema = "cascade_upgrade"
    assert migrate(app_env.admin_dsn, schema, prefix) == tuple(range(1, 74))
    with admin_connection(app_env.admin_dsn, schema) as conn:
        old = conn.execute(
            "SELECT version,checksum FROM schema_migrations ORDER BY version"
        ).fetchall()
    assert migrate(app_env.admin_dsn, schema, revisions) == tuple(m.version for m in revisions)
    with admin_connection(app_env.admin_dsn, schema) as conn:
        new = conn.execute(
            "SELECT version,checksum FROM schema_migrations ORDER BY version"
        ).fetchall()
        functions = conn.execute(
            "SELECT pg_get_functiondef(p.oid) AS definition FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname=%s "
            "AND p.proname IN ('routed_reasoning_decision_current','routed_reasoning_run_write')",
            (schema,),
        ).fetchall()
    assert new[:73] == old
    assert new[73]["version"] == 74
    definitions = "\n".join(row["definition"] for row in functions)
    assert "(planned_stage->'model_requirement') - ARRAY" in definitions
    assert "b.id::text=current_stage->>'policy_id'" in definitions
