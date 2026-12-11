"""Scope automatic Home comparison requests and completion receipts to their owner."""

WORKSPACE_TABLES: tuple[str, ...] = ()
APPEND_ONLY_TABLES = WORKSPACE_TABLES

_OWN_JOB = """job_type NOT LIKE 'home-rebenchmark:%' OR EXISTS (
    SELECT 1 FROM evidence_events e
    WHERE (e.workspace_id,e.id)=(outbox_jobs.workspace_id,outbox_jobs.event_id)
      AND e.event_type='home_rebenchmark_requested'
      AND e.producer_id=pg_catalog.current_setting('potbot.principal_id',true))"""

MIGRATION_STATEMENTS = (
    """ALTER TABLE outbox_jobs DROP CONSTRAINT outbox_completion_receipt,
        ADD CONSTRAINT outbox_completion_receipt CHECK (
            (status<>'completed' OR num_nonnulls(completion_artifact_id,completion_event_id)=1)
            AND (completion_event_id IS NULL OR (status='completed' AND
                 (job_type='workflow_memory_revalidate' OR job_type LIKE 'home-rebenchmark:%')))
        )""",
    """CREATE POLICY home_rebenchmark_event_owner ON evidence_events AS RESTRICTIVE FOR ALL
        USING (event_type NOT IN ('home_rebenchmark_requested','home_rebenchmark_finished')
               OR producer_id=pg_catalog.current_setting('potbot.principal_id',true))
        WITH CHECK (event_type NOT IN ('home_rebenchmark_requested','home_rebenchmark_finished')
                    OR (producer_kind='controller' AND
                        producer_id=pg_catalog.current_setting('potbot.principal_id',true)))""",
    f"""CREATE POLICY home_rebenchmark_job_owner ON outbox_jobs AS RESTRICTIVE FOR ALL
        USING ({_OWN_JOB}) WITH CHECK ({_OWN_JOB})""",
)
