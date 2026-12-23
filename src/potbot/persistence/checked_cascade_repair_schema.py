"""74. Repair checked-route SQL guards without rewriting migration history."""

from potbot.persistence.checked_model_cascade_schema import MIGRATION_STATEMENTS as previous

WORKSPACE_TABLES: tuple[str, ...] = ()
APPEND_ONLY_TABLES: tuple[str, ...] = ()


def _guard() -> str:
    original = next(
        s
        for s in previous
        if s.startswith("CREATE OR REPLACE FUNCTION routed_reasoning_run_write(")
    )
    old = "planned_stage->'model_requirement' - ARRAY['specialization','difficulty']"
    if original.count(old) != 1:
        raise ValueError("Unexpected stage requirement JSON guard")
    return original.replace(
        old, "(planned_stage->'model_requirement') - ARRAY['specialization','difficulty']", 1
    )


def _decision_guard() -> str:
    original = next(
        s
        for s in previous
        if s.startswith("CREATE OR REPLACE FUNCTION routed_reasoning_decision_current(")
    )
    if original.count("stage jsonb;") != 1:
        raise ValueError("Unexpected checked cascade stage declaration")
    # The model_route_policies table also has a column named stage.
    # Use an unambiguous PL/pgSQL variable in the entire cascaded guard.
    return (
        original.replace("stage jsonb;", "current_stage jsonb;")
        .replace("stage:=", "current_stage:=")
        .replace("stage->", "current_stage->")
        .replace("stage||alternative", "current_stage||alternative")
    )


MIGRATION_STATEMENTS = (_guard(), _decision_guard())
