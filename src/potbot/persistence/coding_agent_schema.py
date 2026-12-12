"""68. Workspace-bound coding attempts, outstanding work and append-only tool evidence."""

WORKSPACE_TABLES = ("coding_runs", "coding_receipts")
APPEND_ONLY_TABLES = ("coding_receipts",)
MIGRATION_STATEMENTS = (
    "ALTER TABLE jobs DROP CONSTRAINT jobs_job_type_check",
    "ALTER TABLE jobs ADD CONSTRAINT jobs_job_type_check CHECK (job_type IN "
    "('model.generate','cog.execute','operation.check','coding.run') AND "
    "(job_type='model.generate' OR selected_models='[]'::jsonb) AND "
    "(job_type!='coding.run' OR (owner_principal_id IS NOT NULL AND operation_check_id IS NULL)))",
    """CREATE TABLE coding_runs(
        workspace_id uuid NOT NULL,
        principal_id uuid NOT NULL,
        id uuid NOT NULL,
        job_id uuid NOT NULL,
        episode_id uuid NOT NULL,
        contract_revision_id uuid NOT NULL,
        binding jsonb NOT NULL CHECK(jsonb_typeof(binding)='object'),
        checkpoint jsonb NOT NULL DEFAULT '{}'::jsonb,
        pause_requested boolean NOT NULL DEFAULT false,
        sequence bigint NOT NULL DEFAULT 0,
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(workspace_id,principal_id,id),
        UNIQUE(workspace_id,job_id),
        FOREIGN KEY(workspace_id,principal_id,job_id) REFERENCES jobs(workspace_id,owner_principal_id,id),
        FOREIGN KEY(workspace_id,episode_id,contract_revision_id) REFERENCES contract_revisions(workspace_id,episode_id,id)
    )""",
    "CREATE INDEX coding_history ON coding_runs(workspace_id,principal_id,created_at DESC)",
    """CREATE TABLE coding_receipts(
        workspace_id uuid NOT NULL,
        principal_id uuid NOT NULL,
        run_id uuid NOT NULL,
        sequence bigint NOT NULL,
        job_id uuid NOT NULL,
        observation jsonb NOT NULL CHECK(jsonb_typeof(observation)='object'),
        recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(workspace_id,principal_id,run_id,sequence),
        FOREIGN KEY(workspace_id,principal_id,run_id) REFERENCES coding_runs(workspace_id,principal_id,id),
        FOREIGN KEY(workspace_id,principal_id,job_id) REFERENCES jobs(workspace_id,owner_principal_id,id)
    )""",
)
