"""Protected native connection events; Home's existing command ledger owns intent."""

WORKSPACE_TABLES = ("remote_connection_events", "remote_connection_inventory")
APPEND_ONLY_TABLES = WORKSPACE_TABLES
MIGRATION_STATEMENTS = (
    """CREATE TABLE remote_connection_events (
        workspace_id uuid NOT NULL,
        request_id uuid NOT NULL,
        sequence bigint NOT NULL CHECK(sequence BETWEEN 1 AND 1000000),
        principal_id uuid NOT NULL,
        command_id uuid NOT NULL,
        node_id uuid NOT NULL,
        target_workspace_id uuid NOT NULL,
        review_sha256 text NOT NULL CHECK(review_sha256 ~ '^[0-9a-f]{64}$'),
        state text NOT NULL CHECK(state IN ('accepted','awaiting_unlock','enrolling','activating',
            'connecting','connected','degraded','disconnected','revoked','blocked','needs_reconciliation')),
        reason text NOT NULL CHECK(reason ~ '^[a-z0-9_]{1,100}$'),
        receipt jsonb CHECK(receipt IS NULL OR (jsonb_typeof(receipt)='object' AND octet_length(receipt::text)<=16384)),
        receipt_sha256 text CHECK(receipt_sha256 ~ '^[0-9a-f]{64}$'),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(workspace_id,request_id,sequence),
        CHECK((receipt IS NULL)=(receipt_sha256 IS NULL)),
        FOREIGN KEY(workspace_id,command_id) REFERENCES command_results(workspace_id,id),
        FOREIGN KEY(workspace_id,node_id) REFERENCES remote_nodes(workspace_id,id),
        FOREIGN KEY(workspace_id,principal_id) REFERENCES remote_workspace_owners(workspace_id,principal_id)
    )""",
    "CREATE POLICY native_connection_write ON remote_connection_events AS RESTRICTIVE FOR ALL USING (true) WITH CHECK (false)",
    "CREATE POLICY native_connection_delete ON remote_connection_events AS RESTRICTIVE FOR DELETE USING (false)",
    """CREATE POLICY remote_connection_principal ON command_results AS RESTRICTIVE FOR INSERT
        WITH CHECK(operation<>'remote_connections/v1' OR (
            principal_id=NULLIF(pg_catalog.current_setting('potbot.principal_id',true),'')::uuid
            AND EXISTS(SELECT 1 FROM remote_workspace_owners o WHERE o.workspace_id=command_results.workspace_id
                AND o.principal_id=command_results.principal_id)))""",
    "CREATE INDEX remote_connection_latest ON remote_connection_events(workspace_id,request_id,sequence DESC)",
    """CREATE TABLE remote_connection_inventory (
        workspace_id uuid NOT NULL, request_id uuid NOT NULL, principal_id uuid NOT NULL,
        sequence bigint NOT NULL CHECK(sequence BETWEEN 1 AND 1000000),
        command_id uuid NOT NULL, connection_id uuid NOT NULL, node_id uuid NOT NULL,
        inventory jsonb NOT NULL CHECK(jsonb_typeof(inventory)='object' AND octet_length(inventory::text)<=65536),
        inventory_sha256 text NOT NULL CHECK(inventory_sha256 ~ '^[0-9a-f]{64}$'),
        recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(workspace_id,request_id,sequence),
        FOREIGN KEY(workspace_id,command_id) REFERENCES command_results(workspace_id,id),
        FOREIGN KEY(workspace_id,node_id) REFERENCES remote_nodes(workspace_id,id),
        FOREIGN KEY(workspace_id,principal_id) REFERENCES remote_workspace_owners(workspace_id,principal_id)
    )""",
    "CREATE POLICY native_inventory_write ON remote_connection_inventory AS RESTRICTIVE FOR ALL USING (true) WITH CHECK (false)",
    "CREATE POLICY native_inventory_delete ON remote_connection_inventory AS RESTRICTIVE FOR DELETE USING (false)",
    "CREATE POLICY native_inventory_owner ON remote_connection_inventory AS RESTRICTIVE FOR SELECT "
    "USING(principal_id=NULLIF(pg_catalog.current_setting('potbot.principal_id',true),'')::uuid)",
)
