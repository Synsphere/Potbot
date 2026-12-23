"""72. Freeze optional per-stage model requirements inside the reviewed plan."""

from potbot.persistence.specialist_role_schema import MIGRATION_STATEMENTS as previous

WORKSPACE_TABLES: tuple[str, ...] = ()
APPEND_ONLY_TABLES: tuple[str, ...] = ()


def _guard() -> str:
    original = previous[0]
    pairs = (
        (
            "planned_stage - ARRAY['role','policy_id','request'] <> '{}'::jsonb",
            """planned_stage - ARRAY['role','policy_id','request','model_requirement'] <> '{}'::jsonb
                  OR (planned_stage ? 'model_requirement' AND (
                    jsonb_typeof(planned_stage->'model_requirement') IS DISTINCT FROM 'object'
                    OR NOT (planned_stage->'model_requirement' ?& ARRAY['specialization','difficulty'])
                    OR planned_stage->'model_requirement' - ARRAY['specialization','difficulty'] <> '{}'::jsonb
                    OR COALESCE(planned_stage->'model_requirement'->>'specialization','') NOT IN
                       ('reasoning','coding','evaluation','research','extraction','planning','steering','tool_selection','classification')
                    OR COALESCE(planned_stage->'model_requirement'->>'difficulty','') NOT IN
                       ('auto','simple','standard','complex')
                  ))""",
        ),
        (
            "AND (p.manifest->>'role'='reasoning' OR (ordered_role='critic' AND p.manifest->>'role'='evaluation'))",
            """AND (CASE WHEN planned_stage ? 'model_requirement'
                       THEN p.manifest->>'role'=planned_stage->'model_requirement'->>'specialization'
                       ELSE p.manifest->>'role'='reasoning' OR (ordered_role='critic' AND p.manifest->>'role'='evaluation')
                       END)""",
        ),
    )
    for old, new in pairs:
        if original.count(old) != 1:
            raise ValueError("Unexpected step requirement guard")
        original = original.replace(old, new, 1)
    return original


MIGRATION_STATEMENTS = (_guard(),)
