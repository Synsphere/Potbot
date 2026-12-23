"""77. Permit independently reviewed adjudication role requirements."""

from potbot.persistence.checked_cascade_repair_schema import MIGRATION_STATEMENTS as previous

WORKSPACE_TABLES: tuple[str, ...] = ()
APPEND_ONLY_TABLES: tuple[str, ...] = ()


def _guard() -> str:
    original = next(
        s
        for s in previous
        if s.startswith("CREATE OR REPLACE FUNCTION routed_reasoning_run_write(")
    )
    old = "'steering','tool_selection','classification')"
    if original.count(old) != 1:
        raise ValueError("Unexpected approved specialization predicate")
    return original.replace(old, "'steering','tool_selection','classification','adjudication')", 1)


MIGRATION_STATEMENTS = (_guard(),)
