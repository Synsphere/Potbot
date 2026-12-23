"""75. Admit a reviewed fallback only before any model dispatch is possible."""

from potbot.persistence.checked_cascade_repair_schema import MIGRATION_STATEMENTS as previous

WORKSPACE_TABLES: tuple[str, ...] = ()
APPEND_ONLY_TABLES: tuple[str, ...] = ()


def _guard() -> str:
    original = next(
        s
        for s in previous
        if s.startswith("CREATE OR REPLACE FUNCTION routed_reasoning_decision_current(")
    )
    old = "IF alternative IS NULL OR prior_attempt.id IS NULL\n                OR NOT routed_reasoning_cascade_confirmed(prior_attempt)"
    if original.count(old) != 1:
        raise ValueError("Unexpected prior cascade receipt guard")
    return original.replace(
        old,
        """IF alternative IS NULL OR (
                prior_attempt.id IS NULL AND current_stage->>'policy_id'
                    IS DISTINCT FROM r.plan->'stages'->phase->>'policy_id'
            ) OR (
                prior_attempt.id IS NOT NULL AND NOT (
                    routed_reasoning_cascade_confirmed(prior_attempt)
                    OR routed_reasoning_cascade_undispatched(prior_attempt)
                )
            )""",
        1,
    ).replace(
        "model cascade requires a confirmed settled predecessor and frozen alternative",
        "model cascade requires a settled or demonstrably unsent predecessor and frozen alternative",
    )


MIGRATION_STATEMENTS = (
    """CREATE FUNCTION routed_reasoning_cascade_undispatched(d model_route_decisions)
        RETURNS boolean LANGUAGE sql STABLE AS $$
        SELECT d.id IS NOT NULL
            AND d.request->>'job_type'='model.generate'
            AND (d.check_job_id IS NULL OR EXISTS (
                SELECT 1 FROM jobs c WHERE c.workspace_id=d.workspace_id AND c.id=d.check_job_id
                    AND c.owner_principal_id=d.principal_id AND c.episode_id=d.episode_id
                    AND c.contract_revision_id=d.contract_revision_id
                    AND c.job_type='operation.check' AND c.state IN ('succeeded','failed')
                    AND c.finished_at IS NOT NULL AND NOT c.cancellation_requested
            ))
            AND (d.job_id IS NULL OR EXISTS (
                SELECT 1 FROM jobs j WHERE j.workspace_id=d.workspace_id AND j.id=d.job_id
                    AND j.owner_principal_id=d.principal_id AND j.episode_id=d.episode_id
                    AND j.contract_revision_id=d.contract_revision_id AND j.operation_check_id=d.check_job_id
                    AND j.job_type='model.generate' AND j.state='failed'
                    AND j.finished_at IS NOT NULL AND j.dispatched_at IS NULL
                    AND j.output_bytes=0 AND NOT j.cancellation_requested
            ))
            AND NOT EXISTS (
                SELECT 1 FROM hosted_requests h WHERE h.workspace_id=d.workspace_id
                AND h.job_id IN (d.check_job_id,d.job_id)
            )
        $$""",
    _guard(),
)
