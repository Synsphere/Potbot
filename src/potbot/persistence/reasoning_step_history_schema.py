"""Freeze bounded operational evidence alongside the checked reasoning run that uses it."""

WORKSPACE_TABLES: tuple[str, ...] = ()
APPEND_ONLY_TABLES: tuple[str, ...] = ()

MIGRATION_STATEMENTS = (
    # Existing runs retain their original facts. New runs derive their snapshot from the
    # originating owner's rows as visible to the insert, including for concurrent starts.
    """ALTER TABLE routed_reasoning_runs ADD COLUMN step_history jsonb, ADD COLUMN fact_verdict boolean,
        ADD COLUMN route_choices jsonb CHECK (jsonb_typeof(route_choices)='object'
            AND octet_length(route_choices::text)<=16384)""",
    """CREATE FUNCTION routed_reasoning_history_snapshot(r routed_reasoning_runs)
        RETURNS jsonb LANGUAGE sql STABLE AS $$
        WITH recent AS MATERIALIZED (
            SELECT h.id,h.episode_id,h.plan,h.stage_index,h.state,h.results,h.updated_at,h.fact_verdict
            FROM routed_reasoning_runs h
            WHERE h.workspace_id=r.workspace_id AND h.principal_id=r.principal_id
            ORDER BY h.created_at DESC,h.id DESC LIMIT 32
        ), stages AS (
            SELECT s.ordinal::int-1 AS phase,s.stage->>'role' AS role,p.id AS policy_id,p.epoch,
                p.id=(s.stage->>'policy_id')::uuid AS is_selected,p.manifest,pr.recipe,pr.recipe_sha256,
                (SELECT id FROM model_route_reviews rev WHERE rev.workspace_id=p.workspace_id
                    AND rev.policy_id=p.id ORDER BY revision DESC LIMIT 1) AS review_id,
                (p.stage='shadow' AND model_route_current(r.workspace_id,p.id) IS NOT NULL
                    AND NOT EXISTS (SELECT 1 FROM model_route_canaries c
                        WHERE c.workspace_id=p.workspace_id AND c.candidate_id=p.id)) AS review_current
            FROM jsonb_array_elements(r.plan->'stages') WITH ORDINALITY AS s(stage,ordinal)
            CROSS JOIN LATERAL (
                SELECT s.stage->>'policy_id' AS policy
                UNION
                SELECT option->>'policy_id' FROM jsonb_array_elements(
                    r.route_choices->'stages'->(s.stage->>'role')->'candidates'
                ) option
            ) shortlist
            JOIN model_route_policies p ON p.workspace_id=r.workspace_id AND p.principal_id=r.principal_id
                AND p.id=shortlist.policy::uuid
            JOIN model_route_prompt_recipes pr ON pr.workspace_id=p.workspace_id AND pr.policy_id=p.id
        ), samples AS (
            SELECT s.phase,s.policy_id,h.episode_id,d.id AS decision_id,h.updated_at,
                h.results->s.phase->>'decision_id'=d.id::text AS adopted,
                h.state='completed' AS workflow_completed,rv.verdict,
                CASE WHEN s.phase=2 AND h.plan ? 'answer_check' THEN
                    CASE WHEN h.state='completed' THEN true ELSE h.fact_verdict END
                END AS fact_passed
            FROM recent h
            JOIN episodes e ON e.workspace_id=r.workspace_id AND e.id=h.episode_id
            JOIN episodes task ON task.workspace_id=e.workspace_id AND task.id=r.episode_id
                AND e.repository_id=task.repository_id AND e.id<>task.id
            JOIN stages s ON h.plan->'stages'->s.phase->>'policy_id'=s.policy_id::text
            JOIN model_route_decisions d ON d.workspace_id=r.workspace_id AND d.principal_id=r.principal_id
                AND d.policy_id=s.policy_id AND d.epoch=s.epoch AND d.review_id=s.review_id
                AND d.allocation_key='rrun-v1:'||h.id::text||':'||s.phase::text
                AND d.episode_id=h.episode_id
            LEFT JOIN model_route_outcome_reviews rv ON rv.workspace_id=d.workspace_id
                AND rv.decision_id=d.id AND rv.policy_id=d.policy_id
            WHERE (h.plan->'answer_check'->>'kind') IS NOT DISTINCT FROM (r.plan->'answer_check'->>'kind')
        ), profiles AS (
        SELECT s.phase,s.policy_id,s.is_selected,jsonb_build_object(
            'step',s.role,'model',s.recipe->>'model','policy_id',s.policy_id,'epoch',s.epoch,
            'review_id',s.review_id,'review_current',s.review_current,'recipe_sha256',s.recipe_sha256,
            'runtime_sha256',s.manifest->'baseline'->>'runtime_identity_sha256',
            'evaluation_plan_sha256',s.manifest->>'evaluation_plan_sha256',
            'attempts',a.n,'tasks',a.tasks,'adopted',a.adopted,'completed_workflows',a.completed,
            'reviewed_acceptable',a.accepted,'reviewed_regression',a.regressed,
            'reviewed_inconclusive',a.inconclusive,'fact_passes',a.passes,'fact_failures',a.failures,
            'last_graded_decision',a.last_id,'check_kind',r.plan->'answer_check'->>'kind',
            'verification_focus',CASE WHEN s.phase=2 AND s.review_current AND a.last_pass=false
                AND s.recipe->>'context_profile'='checked_step_feedback_v1'
                THEN r.plan->'answer_check'->>'kind' END
        ) AS snapshot
        FROM stages s CROSS JOIN LATERAL (
            SELECT count(*) AS n,count(DISTINCT episode_id) AS tasks,count(*) FILTER(WHERE adopted) AS adopted,
                count(*) FILTER(WHERE workflow_completed) AS completed,
                count(*) FILTER(WHERE verdict='acceptable') AS accepted,
                count(*) FILTER(WHERE verdict='regression') AS regressed,
                count(*) FILTER(WHERE verdict='inconclusive') AS inconclusive,
                count(*) FILTER(WHERE fact_passed) AS passes,count(*) FILTER(WHERE NOT fact_passed) AS failures,
                (array_agg(fact_passed ORDER BY updated_at DESC,decision_id DESC)
                    FILTER(WHERE fact_passed IS NOT NULL))[1] AS last_pass,
                (array_agg(decision_id ORDER BY updated_at DESC,decision_id DESC)
                    FILTER(WHERE fact_passed IS NOT NULL))[1] AS last_id
            FROM samples WHERE phase=s.phase AND policy_id=s.policy_id
        ) a
        )
        SELECT jsonb_agg(chosen.snapshot || jsonb_build_object('alternatives',COALESCE((
            SELECT jsonb_agg(alt.snapshot - 'verification_focus' ORDER BY alt.policy_id)
            FROM profiles alt WHERE alt.phase=chosen.phase AND NOT alt.is_selected
        ),'[]'::jsonb)) ORDER BY chosen.phase)
        FROM profiles chosen WHERE chosen.is_selected
        $$""",
    # A user-written error label alone cannot teach a failing answer. Read the
    # original completed, identified provider invocation and apply migration 55's grader.
    """CREATE FUNCTION routed_reasoning_failed_fact(r routed_reasoning_runs)
        RETURNS boolean LANGUAGE sql STABLE AS $$
        SELECT CASE WHEN octet_length(reply.text)=j.output_bytes
                     AND NOT routed_reasoning_answer_matches(r.plan->'answer_check',reply.text)
                    THEN false END
        FROM model_route_decisions d
        JOIN model_route_compiled_prompts c ON c.workspace_id=d.workspace_id
            AND c.principal_id=d.principal_id AND c.decision_id=d.id
            AND c.facts->'context'->'answer_check'=r.plan->'answer_check'
        JOIN jobs j ON j.workspace_id=d.workspace_id AND j.id=d.job_id
            AND j.owner_principal_id=d.principal_id AND j.operation_check_id=d.check_job_id
        JOIN hosted_requests h ON h.workspace_id=j.workspace_id AND h.job_id=j.id
        JOIN hosted_invocations i ON i.workspace_id=h.workspace_id AND i.id=h.id
        CROSS JOIN LATERAL (
            SELECT string_agg(data->>'text','' ORDER BY sequence) AS text FROM job_events
            WHERE workspace_id=j.workspace_id AND job_id=j.id AND event_type='job.output'
        ) reply
        WHERE d.workspace_id=r.workspace_id AND d.principal_id=r.principal_id
            AND d.policy_id=(r.plan->'stages'->2->>'policy_id')::uuid
            AND d.allocation_key='rrun-v1:'||r.id::text||':2'
            AND d.episode_id=r.episode_id AND d.contract_revision_id=r.contract_revision_id
            AND j.job_type='model.generate' AND j.state='succeeded' AND j.dispatched_at IS NOT NULL
            AND j.finished_at IS NOT NULL AND j.output_bytes BETWEEN 1 AND 16384
            AND i.status='completed' AND i.result->>'finish_reason'='stop'
            AND i.result->>'model'=j.selected_models->0->>'model'
            AND i.result->>'provider'=j.selected_models->0->>'provider'
            AND i.result->>'role'=j.selected_models->0->>'role'
            AND j.result->'invocation_ids'=jsonb_build_array(h.id::text)
        $$""",
    """CREATE FUNCTION routed_reasoning_history_write() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP='INSERT' THEN
                IF NEW.step_history IS NOT NULL OR NEW.fact_verdict IS NOT NULL THEN
                    RAISE EXCEPTION 'step history is derived from owned decisions' USING ERRCODE='55000';
                END IF;
                NEW.step_history:=routed_reasoning_history_snapshot(NEW);
            ELSIF NEW.route_choices IS DISTINCT FROM OLD.route_choices
                OR NEW.step_history IS DISTINCT FROM OLD.step_history
                OR NEW.fact_verdict IS DISTINCT FROM OLD.fact_verdict THEN
                RAISE EXCEPTION 'step observations cannot be supplied or replaced' USING ERRCODE='55000';
            ELSIF NEW.plan ? 'answer_check' THEN
                IF NEW.state='completed' THEN
                    NEW.fact_verdict:=true;
                ELSIF NEW.state='blocked' AND NEW.stage_index=2 AND NEW.error_code='answer_check_failed' THEN
                    NEW.fact_verdict:=routed_reasoning_failed_fact(NEW);
                END IF;
            END IF;
            RETURN NEW;
        END $$""",
    """CREATE TRIGGER routed_reasoning_step_history_write BEFORE INSERT OR UPDATE ON routed_reasoning_runs
        FOR EACH ROW EXECUTE FUNCTION routed_reasoning_history_write()""",
    """CREATE FUNCTION routed_reasoning_focus_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE d model_route_decisions%ROWTYPE; r routed_reasoning_runs%ROWTYPE; focus text;
        BEGIN
            SELECT * INTO d FROM model_route_decisions WHERE workspace_id=NEW.workspace_id
                AND principal_id=NEW.principal_id AND id=NEW.decision_id;
            IF d.allocation_key LIKE 'rrun-v1:%' THEN
                r:=routed_reasoning_decision_current(d);
                focus:=r.step_history->r.stage_index->>'verification_focus';
                IF focus IS NOT NULL AND (r.step_history->r.stage_index->>'review_id' IS DISTINCT FROM d.review_id::text
                    OR (r.step_history->r.stage_index->>'epoch')::bigint IS DISTINCT FROM d.epoch) THEN
                    RAISE EXCEPTION 'step feedback review has changed' USING ERRCODE='55000';
                END IF;
            ELSIF NOT EXISTS (
                SELECT 1 FROM model_route_prompt_recipes pr WHERE pr.workspace_id=d.workspace_id
                    AND pr.policy_id=d.policy_id AND pr.recipe->>'context_profile'='checked_step_feedback_v1'
            ) THEN
                RETURN NEW;
            END IF;
            IF NEW.facts->'context'->'checked_step_focus' IS DISTINCT FROM to_jsonb(focus) THEN
                RAISE EXCEPTION 'compiled feedback differs from the frozen step' USING ERRCODE='55000';
            END IF;
            RETURN NEW;
        END $$""",
    """CREATE TRIGGER routed_reasoning_step_focus BEFORE INSERT ON model_route_compiled_prompts
        FOR EACH ROW EXECUTE FUNCTION routed_reasoning_focus_guard()""",
)
