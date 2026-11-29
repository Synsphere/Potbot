"""Private event receipts for workflow revalidation completions."""

WORKSPACE_TABLES: tuple[str, ...] = ()
APPEND_ONLY_TABLES = WORKSPACE_TABLES

MIGRATION_STATEMENTS = (
    """ALTER TABLE outbox_jobs
        ADD COLUMN completion_event_id uuid,
        ADD FOREIGN KEY (workspace_id,completion_event_id) REFERENCES evidence_events(workspace_id,id),
        DROP CONSTRAINT outbox_jobs_check1,
        ADD CONSTRAINT outbox_completion_receipt CHECK (
            (status<>'completed' OR num_nonnulls(completion_artifact_id,completion_event_id)=1)
            AND (completion_event_id IS NULL OR
                 (status='completed' AND job_type='workflow_memory_revalidate'))
        )
    """,
    """CREATE POLICY workflow_revalidation_completion_scope ON evidence_events AS RESTRICTIVE FOR ALL
        USING(event_type<>'workflow_memory_revalidation_completed' OR
              producer_id=pg_catalog.current_setting('potbot.principal_id',true))
        WITH CHECK(event_type<>'workflow_memory_revalidation_completed' OR
                   (producer_kind='controller' AND
                    producer_id=pg_catalog.current_setting('potbot.principal_id',true)))
    """,
)
