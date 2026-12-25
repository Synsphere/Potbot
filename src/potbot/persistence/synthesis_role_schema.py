"""78. Add independent synthesis specialization without rewriting old grants."""

from potbot.persistence.adjudication_role_schema import MIGRATION_STATEMENTS as previous

WORKSPACE_TABLES: tuple[str, ...] = ()
APPEND_ONLY_TABLES: tuple[str, ...] = ()


def _guard() -> str:
    statement = previous[0]
    changes = (
        ("'classification','adjudication')", "'classification','adjudication','synthesis')"),
        (
            "ELSE p.manifest->>'role'='reasoning' OR (ordered_role='critic' AND p.manifest->>'role'='evaluation')",
            "ELSE p.manifest->>'role'='reasoning' OR (ordered_role='critic' AND p.manifest->>'role'='evaluation') "
            "OR (ordered_role='synthesizer' AND p.manifest->>'role'='synthesis')",
        ),
    )
    for old, new in changes:
        if statement.count(old) != 1:
            raise ValueError("Unexpected synthesis specialization predicate")
        statement = statement.replace(old, new, 1)
    return statement


MIGRATION_STATEMENTS = (_guard(),)
