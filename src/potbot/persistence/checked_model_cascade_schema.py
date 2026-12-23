"""73. Bounded model-only succession with confirmed settled predecessor receipts."""

from potbot.persistence import (
    routed_reasoning_output_limit_schema as prior,
)
from potbot.persistence import (
    step_model_requirements_schema as requirements,
)

WORKSPACE_TABLES: tuple[str, ...] = ()
APPEND_ONLY_TABLES: tuple[str, ...] = ()


def _amend(sql: str, *pairs: tuple[str, str]) -> str:
    for old, new in pairs:
        if sql.count(old) != 1:
            raise ValueError("Unexpected checked cascade guard")
        sql = sql.replace(old, new, 1)
    return sql


def _previous(name: str) -> str:
    return next(
        s for s in prior.MIGRATION_STATEMENTS if s.startswith(f"CREATE OR REPLACE FUNCTION {name}(")
    )


MIGRATION_STATEMENTS = (
    """CREATE FUNCTION routed_reasoning_effective_stage(r routed_reasoning_runs, phase integer)
        RETURNS jsonb LANGUAGE sql STABLE AS $$
        SELECT COALESCE((
            SELECT (r.plan->'stages'->phase)||f.value
            FROM jsonb_array_elements(
                COALESCE(r.route_choices->'stages'->(r.plan->'stages'->phase->>'role')
                    ->'fallback_requests','[]'::jsonb)
            ) WITH ORDINALITY AS f(value,ordinal)
            WHERE EXISTS (
                SELECT 1 FROM model_route_decisions d
                WHERE d.workspace_id=r.workspace_id AND d.principal_id=r.principal_id
                  AND d.policy_id::text=f.value->>'policy_id'
                  AND d.allocation_key=routed_reasoning_attempt_key(r.id,phase,false)
            ) ORDER BY f.ordinal DESC LIMIT 1
        ),r.plan->'stages'->phase)
        $$""",
    """CREATE FUNCTION routed_reasoning_cascade_confirmed(d model_route_decisions)
        RETURNS boolean LANGUAGE sql STABLE AS $$
        SELECT count(*)=1 AND COALESCE(bool_and(
            j.job_type='model.generate'
            AND j.state IN ('succeeded','failed')
            AND j.dispatched_at IS NOT NULL AND j.finished_at IS NOT NULL
            AND j.operation_check_id=d.check_job_id
            AND j.episode_id=d.episode_id AND j.contract_revision_id=d.contract_revision_id
            AND jsonb_array_length(j.selected_models)=1
            AND j.result->'invocation_ids'=jsonb_build_array(h.id::text)
            AND (SELECT count(*) FROM hosted_requests q WHERE q.workspace_id=j.workspace_id AND q.job_id=j.id)=1
            AND i.status='completed'
            AND ((j.state='succeeded' AND i.result->>'finish_reason'='stop')
                 OR (j.state='failed' AND i.result->>'finish_reason'='length'))
            AND i.result->>'model'=j.selected_models->0->>'model'
            AND i.result->>'provider'=j.selected_models->0->>'provider'
            AND i.result->>'role'=j.selected_models->0->>'role'
            AND b.status='settled' AND u.id IS NOT NULL
        ),false)
        FROM jobs j
        JOIN hosted_requests h ON h.workspace_id=j.workspace_id AND h.job_id=j.id
        JOIN hosted_invocations i ON i.workspace_id=h.workspace_id AND i.id=h.id
        JOIN budget_reservations b ON b.workspace_id=i.workspace_id AND b.id=i.reservation_id
            AND b.episode_id=d.episode_id
        JOIN budget_usage u ON u.workspace_id=b.workspace_id AND u.reservation_id=b.id
            AND u.episode_id=b.episode_id
        WHERE j.workspace_id=d.workspace_id AND j.id=d.job_id
            AND j.owner_principal_id=d.principal_id
        $$""",
    _amend(
        _previous("routed_reasoning_decision_current"),
        (
            "stage jsonb; phase integer;",
            "stage jsonb; phase integer; choice jsonb; alternative jsonb; prior_attempt model_route_decisions%ROWTYPE;",
        ),
        (
            "stage:=r.plan->'stages'->phase;",
            """stage:=routed_reasoning_effective_stage(r,phase);
        IF stage->>'policy_id' IS DISTINCT FROM d.policy_id::text THEN
            choice:=r.route_choices->'stages'->(stage->>'role');
            SELECT f.value INTO alternative FROM jsonb_array_elements(
                COALESCE(choice->'fallback_requests','[]'::jsonb)) WITH ORDINALITY f(value,ordinal)
                WHERE f.value->>'policy_id'=d.policy_id::text
                  AND f.ordinal > COALESCE((
                      SELECT p.ordinal FROM jsonb_array_elements(choice->'fallback_requests')
                      WITH ORDINALITY p(value,ordinal)
                      WHERE p.value->>'policy_id'=stage->>'policy_id'),0);
            SELECT * INTO prior_attempt FROM model_route_decisions first_attempt
                WHERE first_attempt.workspace_id=r.workspace_id
                  AND first_attempt.principal_id=r.principal_id
                  AND first_attempt.policy_id::text=stage->>'policy_id'
                  AND first_attempt.allocation_key=routed_reasoning_effective_key(
                    r.workspace_id,r.principal_id,r.id,phase,stage->>'policy_id');
            IF alternative IS NULL OR prior_attempt.id IS NULL
                OR NOT routed_reasoning_cascade_confirmed(prior_attempt)
                OR d.allocation_key<>routed_reasoning_attempt_key(r.id,phase,false)
                OR stage->'request'->>'job_type'<>'model.generate'
                OR alternative->'request'->>'job_type'<>'model.generate'
                OR alternative->'request'->'input' IS DISTINCT FROM stage->'request'->'input'
                OR alternative->'request'->>'episode_id' IS DISTINCT FROM r.episode_id::text
                OR alternative->'request'->'selected_models'->0->>'role'
                   IS DISTINCT FROM stage->'request'->'selected_models'->0->>'role'
                OR NOT COALESCE(choice->'qualification'->'ordered_policy_ids' @> jsonb_build_array(d.policy_id::text),false)
                OR NOT COALESCE(choice->'runtime_pins' ? d.policy_id::text,false)
                OR choice->'runtime_pins'->>d.policy_id::text IS NOT DISTINCT FROM choice->'runtime_pins'->>(stage->>'policy_id')
                OR NOT EXISTS (
                    SELECT 1 FROM model_route_policies p
                    JOIN model_route_policies b ON b.workspace_id=p.workspace_id
                        AND b.id::text=stage->>'policy_id'
                    JOIN model_route_prompt_recipes pr ON pr.workspace_id=p.workspace_id AND pr.policy_id=p.id
                    JOIN model_route_prompt_recipes br ON br.workspace_id=b.workspace_id AND br.policy_id=b.id
                    WHERE p.workspace_id=r.workspace_id AND p.id=d.policy_id
                        AND p.principal_id=r.principal_id AND b.principal_id=r.principal_id
                        AND p.reviewer_id=b.reviewer_id
                        AND p.manifest->>'role'=b.manifest->>'role'
                        AND p.manifest->>'atomic_kind'=b.manifest->>'atomic_kind'
                        AND p.manifest->>'evaluation_plan_sha256'=b.manifest->>'evaluation_plan_sha256'
                        AND pr.recipe->>'role'=stage->>'role'
                        AND pr.recipe->>'variant'=br.recipe->>'variant'
                        AND pr.recipe->'output_contract' IS NOT DISTINCT FROM br.recipe->'output_contract'
                        AND NOT (pr.recipe ?| ARRAY['context_profile','protected_study'])
                        AND NOT (br.recipe ?| ARRAY['context_profile','protected_study'])
                        AND EXISTS (
                            SELECT 1 FROM jsonb_array_elements(choice->'candidates') c
                            WHERE c->>'policy_id'=p.id::text
                                AND c->'epoch'=to_jsonb(d.epoch)
                                AND c->>'review_id'=d.review_id::text
                                AND c->>'status'='available'
                        )
                )
            THEN RAISE EXCEPTION 'model cascade requires a confirmed settled predecessor and frozen alternative'
                USING ERRCODE='55000'; END IF;
            stage:=stage||alternative;
        END IF;""",
        ),
    ),
    _amend(
        requirements.MIGRATION_STATEMENTS[0],
        (
            "d.policy_id::text=OLD.plan->'stages'->OLD.stage_index->>'policy_id'",
            "d.policy_id::text=routed_reasoning_effective_stage(OLD,OLD.stage_index)->>'policy_id'",
        ),
    ),
    _amend(
        _previous("routed_reasoning_verified_completion"),
        (
            "AND d.allocation_key=routed_reasoning_effective_key(",
            "AND d.policy_id::text=routed_reasoning_effective_stage(OLD,2)->>'policy_id'\n            AND d.allocation_key=routed_reasoning_effective_key(",
        ),
    ),
    _amend(
        _previous("routed_reasoning_failed_fact"),
        (
            "d.policy_id=(r.plan->'stages'->2->>'policy_id')::uuid",
            "d.policy_id=(routed_reasoning_effective_stage(r,2)->>'policy_id')::uuid",
        ),
    ),
    _amend(
        _previous("routed_reasoning_history_snapshot"),
        (
            "SELECT h.id,h.episode_id,h.plan,h.stage_index,h.state,h.results,h.updated_at,h.fact_verdict",
            "SELECT h AS historical_run,h.id,h.episode_id,h.plan,h.stage_index,h.state,h.results,h.updated_at,h.fact_verdict",
        ),
        (
            "JOIN stages s ON h.plan->'stages'->s.phase->>'policy_id'=s.policy_id::text",
            "JOIN stages s ON routed_reasoning_effective_stage(h.historical_run,s.phase)->>'policy_id'=s.policy_id::text",
        ),
    ),
)
