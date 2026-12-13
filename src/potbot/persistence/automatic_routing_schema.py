"""69. Private benchmark counters and leases for one authenticated operator."""

WORKSPACE_TABLES = ("automatic_routing_state",)
APPEND_ONLY_TABLES: tuple[str, ...] = ()
MIGRATION_STATEMENTS = (
    """CREATE TABLE automatic_routing_state (
        workspace_id uuid NOT NULL,
        principal_id uuid NOT NULL,
        ledger jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(ledger)='object'),
        PRIMARY KEY (workspace_id,principal_id),
        FOREIGN KEY (workspace_id,principal_id)
            REFERENCES workspace_memberships(workspace_id,principal_id) ON DELETE CASCADE
    )""",
    """CREATE POLICY automatic_routing_owner ON automatic_routing_state
        AS RESTRICTIVE FOR ALL
        USING (principal_id::text=pg_catalog.current_setting('potbot.principal_id',true))
        WITH CHECK (principal_id::text=pg_catalog.current_setting('potbot.principal_id',true))""",
)
