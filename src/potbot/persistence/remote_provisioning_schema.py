"""Migration 60: protected receipts for setup-authorized native provisioning."""

WORKSPACE_TABLES = ("remote_provisioning_events",)
APPEND_ONLY_TABLES = WORKSPACE_TABLES
MIGRATION_STATEMENTS = (
    """CREATE TABLE remote_provisioning_events (
        workspace_id uuid NOT NULL,
        request_id uuid NOT NULL,
        sequence bigint NOT NULL CHECK(sequence BETWEEN 1 AND 100),
        principal_id uuid NOT NULL,
        command_id uuid NOT NULL,
        review_sha256 text NOT NULL CHECK(review_sha256 ~ '^[0-9a-f]{64}$'),
        state text NOT NULL CHECK(state IN ('accepted','inspected','preparing','prepared',
            'blocked','awaiting_unlock','needs_reconciliation')),
        reason text NOT NULL CHECK(reason ~ '^[a-z0-9_]{1,100}$'),
        receipt jsonb CHECK(receipt IS NULL OR (jsonb_typeof(receipt)='object'
            AND octet_length(receipt::text)<=131072)),
        receipt_sha256 text CHECK(receipt_sha256 ~ '^[0-9a-f]{64}$'),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(workspace_id,request_id,sequence),
        CHECK((receipt IS NULL)=(receipt_sha256 IS NULL)),
        FOREIGN KEY(workspace_id,command_id) REFERENCES command_results(workspace_id,id),
        FOREIGN KEY(workspace_id,principal_id)
            REFERENCES remote_workspace_owners(workspace_id,principal_id)
    )""",
    "CREATE POLICY native_provisioning_write ON remote_provisioning_events AS RESTRICTIVE "
    "FOR ALL USING (true) WITH CHECK (false)",
    "CREATE POLICY native_provisioning_delete ON remote_provisioning_events AS RESTRICTIVE "
    "FOR DELETE USING (false)",
    """CREATE POLICY remote_provisioning_principal ON command_results AS RESTRICTIVE
        FOR INSERT WITH CHECK(operation<>'remote_provisioning/v1' OR (
            principal_id=NULLIF(pg_catalog.current_setting('potbot.principal_id',true),'')::uuid
            AND EXISTS(SELECT 1 FROM remote_workspace_owners o
                WHERE o.workspace_id=command_results.workspace_id
                AND o.principal_id=command_results.principal_id)))""",
    "CREATE INDEX remote_provisioning_latest ON remote_provisioning_events "
    "(workspace_id,request_id,sequence DESC)",
)
