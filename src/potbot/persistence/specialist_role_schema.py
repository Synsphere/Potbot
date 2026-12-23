"""71. Admit explicitly reviewed specialist roles without changing prior migration ledgers."""

from potbot.persistence import routed_reasoning_output_limit_schema as prior

WORKSPACE_TABLES: tuple[str, ...] = ()
APPEND_ONLY_TABLES: tuple[str, ...] = ()


def _routed_role_guard() -> str:
    original = next(
        s
        for s in prior.MIGRATION_STATEMENTS
        if s.startswith("CREATE OR REPLACE FUNCTION routed_reasoning_run_write(")
    )
    old = "AND p.manifest->>'role'='reasoning'"
    new = "AND (p.manifest->>'role'='reasoning' OR (ordered_role='critic' AND p.manifest->>'role'='evaluation'))"
    if original.count(old) != 1:
        raise ValueError("Unexpected routed reasoning specialist guard")
    return original.replace(old, new, 1)


MIGRATION_STATEMENTS = (_routed_role_guard(),)
