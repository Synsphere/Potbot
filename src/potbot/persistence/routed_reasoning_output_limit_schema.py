"""Migration 67: one compact retry for a confirmed checked reasoning token limit."""

from __future__ import annotations

from potbot.persistence import (
    reasoning_step_history_schema,
    routed_fact_check_schema,
    routed_reasoning_guidance_schema,
    routed_reasoning_schema,
)

WORKSPACE_TABLES: tuple[str, ...] = ()
APPEND_ONLY_TABLES: tuple[str, ...] = ()


def _amend(statements: tuple[str, ...], name: str, *replacements: tuple[str, str]) -> str:
    """Retain the original guard and change only the named recovery conditions."""
    original = next(
        s
        for s in statements
        if s.startswith((f"CREATE FUNCTION {name}(", f"CREATE OR REPLACE FUNCTION {name}("))
    )
    result = original.replace("CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ", 1)
    for old, new in replacements:
        if result.count(old) != 1:
            raise ValueError(f"Unexpected original {name} guard")
        result = result.replace(old, new, 1)
    return result


MIGRATION_STATEMENTS = (
    """CREATE FUNCTION routed_reasoning_attempt_key(run_id uuid, phase integer, retry boolean)
        RETURNS text LANGUAGE sql IMMUTABLE STRICT AS $$
        SELECT 'rrun-v1:'||run_id::text||':'||phase::text||
            CASE WHEN retry THEN ':retry' ELSE '' END
        $$""",
    """CREATE FUNCTION routed_reasoning_effective_key(
            workspace uuid, principal uuid, run_id uuid, phase integer, policy text)
        RETURNS text LANGUAGE sql STABLE STRICT AS $$
        SELECT routed_reasoning_attempt_key(run_id,phase,EXISTS (
            SELECT 1 FROM model_route_decisions d
              WHERE d.workspace_id=workspace AND d.principal_id=principal
                AND d.policy_id::text=policy
                AND d.allocation_key=routed_reasoning_attempt_key(run_id,phase,true)
        ))
        $$""",
    """CREATE FUNCTION routed_reasoning_output_limited(d model_route_decisions)
        RETURNS boolean LANGUAGE sql STABLE AS $$
        SELECT EXISTS (
            SELECT 1 FROM jobs j JOIN hosted_requests q
              ON q.workspace_id=j.workspace_id AND q.job_id=j.id
            JOIN hosted_invocations i ON i.workspace_id=q.workspace_id AND i.id=q.id
            WHERE j.workspace_id=d.workspace_id AND j.id=d.job_id
                AND j.owner_principal_id=d.principal_id AND j.episode_id=d.episode_id
                AND j.contract_revision_id=d.contract_revision_id
                AND j.operation_check_id=d.check_job_id
                AND j.job_type='model.generate' AND j.state='failed'
                AND j.dispatched_at IS NOT NULL AND j.finished_at IS NOT NULL
                AND jsonb_array_length(j.selected_models)=1
                AND j.result->'invocation_ids'=jsonb_build_array(q.id::text)
                AND i.status='completed' AND i.result->>'finish_reason'='length'
                AND i.result->>'model'=j.selected_models->0->>'model'
                AND i.result->>'provider'=j.selected_models->0->>'provider'
                AND i.result->>'role'=j.selected_models->0->>'role'
        )
        $$""",
    _amend(
        routed_reasoning_schema.MIGRATION_STATEMENTS,
        "routed_reasoning_decision_current",
        (":[0-2]$'", ":[0-2](:retry)?$'"),
        (
            "        RETURN r;",
            """        IF d.allocation_key=routed_reasoning_attempt_key(r.id,phase,true) THEN
            IF NOT EXISTS (
                SELECT 1 FROM model_route_decisions first_attempt
                WHERE first_attempt.workspace_id=r.workspace_id
                    AND first_attempt.principal_id=r.principal_id
                    AND first_attempt.policy_id=d.policy_id
                    AND first_attempt.episode_id=r.episode_id
                    AND first_attempt.contract_revision_id=r.contract_revision_id
                    AND first_attempt.epoch=d.epoch
                    AND first_attempt.review_id IS NOT DISTINCT FROM d.review_id
                    AND first_attempt.allocation_key=routed_reasoning_attempt_key(r.id,phase,false)
                    AND routed_reasoning_output_limited(first_attempt)
            ) THEN RAISE EXCEPTION 'reasoning retry requires the original token-limit receipt'
                USING ERRCODE='55000'; END IF;
        ELSIF d.allocation_key IS DISTINCT FROM routed_reasoning_effective_key(
            r.workspace_id,r.principal_id,r.id,phase,d.policy_id::text)
        THEN RAISE EXCEPTION 'the reasoning stage is already retrying'
            USING ERRCODE='55000'; END IF;
        RETURN r;""",
        ),
    ),
    _amend(
        routed_reasoning_guidance_schema.MIGRATION_STATEMENTS,
        "routed_reasoning_compilation_guard",
        (
            "OR (r.stage_index=0 AND context IS DISTINCT FROM '{}'::jsonb)",
            """OR context->'output_limit_retry' IS DISTINCT FROM
            (CASE WHEN d.allocation_key=routed_reasoning_attempt_key(r.id,r.stage_index,true)
                THEN 'true'::jsonb END)
          OR (r.stage_index=0 AND context - 'output_limit_retry' IS DISTINCT FROM '{}'::jsonb)""",
        ),
    ),
    _amend(
        routed_reasoning_schema.MIGRATION_STATEMENTS,
        "routed_reasoning_run_write",
        (
            "d.allocation_key='rrun-v1:'||OLD.id::text||':'||OLD.stage_index::text",
            """d.allocation_key=routed_reasoning_effective_key(
                          OLD.workspace_id,OLD.principal_id,OLD.id,OLD.stage_index,d.policy_id::text)""",
        ),
    ),
    _amend(
        routed_fact_check_schema.MIGRATION_STATEMENTS,
        "routed_reasoning_verified_completion",
        (
            "d.allocation_key='rrun-v1:'||OLD.id::text||':2'",
            """d.allocation_key=routed_reasoning_effective_key(
                OLD.workspace_id,OLD.principal_id,OLD.id,2,d.policy_id::text)""",
        ),
    ),
    _amend(
        reasoning_step_history_schema.MIGRATION_STATEMENTS,
        "routed_reasoning_history_snapshot",
        (
            "d.allocation_key='rrun-v1:'||h.id::text||':'||s.phase::text",
            """d.allocation_key=routed_reasoning_effective_key(
                    r.workspace_id,r.principal_id,h.id,s.phase,s.policy_id::text)""",
        ),
    ),
    _amend(
        reasoning_step_history_schema.MIGRATION_STATEMENTS,
        "routed_reasoning_failed_fact",
        (
            "d.allocation_key='rrun-v1:'||r.id::text||':2'",
            """d.allocation_key=routed_reasoning_effective_key(
                r.workspace_id,r.principal_id,r.id,2,d.policy_id::text)""",
        ),
    ),
)
