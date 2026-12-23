"""76. Group exactly two possible model dispatches as one causal boundary."""

WORKSPACE_TABLES: tuple[str, ...] = ()
APPEND_ONLY_TABLES: tuple[str, ...] = ()

MIGRATION_STATEMENTS = (
    "ALTER TABLE reasoning_runtime_dispatches ADD COLUMN fork_id uuid",
    "ALTER TABLE reasoning_runtime_dispatches ADD CONSTRAINT reasoning_fork_model_only "
    "CHECK(fork_id IS NULL OR kind='model')",
    "CREATE INDEX reasoning_fork_dispatch_group ON reasoning_runtime_dispatches(workspace_id,run_id,fork_id) WHERE fork_id IS NOT NULL",
)
