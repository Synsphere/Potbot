"""Private workflow applicability receipts and dependency index."""

WORKSPACE_TABLES = (
    "workflow_memory_guards",
    "workflow_memory_targets",
    "workflow_memory_assessments",
)
APPEND_ONLY_TABLES = WORKSPACE_TABLES

MIGRATION_STATEMENTS = (
    """CREATE TABLE workflow_memory_guards (
        workspace_id uuid NOT NULL, principal_id uuid NOT NULL, repository_id uuid NOT NULL,
        item_id uuid NOT NULL, revision_id uuid NOT NULL, dependency_keys text[] NOT NULL,
        body jsonb NOT NULL CHECK(jsonb_typeof(body)='object' AND octet_length(body::text)<=65536),
        digest text NOT NULL CHECK(digest ~ '^[a-f0-9]{64}$'),
        proof_mac text NOT NULL CHECK(proof_mac ~ '^[a-f0-9]{64}$'),
        PRIMARY KEY(workspace_id,principal_id,revision_id),
        FOREIGN KEY(workspace_id,principal_id,item_id,revision_id)
            REFERENCES memory_revisions(workspace_id,principal_id,item_id,id),
        FOREIGN KEY(workspace_id,repository_id) REFERENCES repositories(workspace_id,id),
        CHECK(cardinality(dependency_keys) BETWEEN 1 AND 35)
    )""",
    """CREATE INDEX workflow_guard_scope
        ON workflow_memory_guards(workspace_id,principal_id,repository_id)""",
    """CREATE INDEX workflow_guard_dependencies
        ON workflow_memory_guards USING gin(dependency_keys)""",
    """CREATE TABLE workflow_memory_targets (
        workspace_id uuid NOT NULL, principal_id uuid NOT NULL, repository_id uuid NOT NULL,
        target text NOT NULL CHECK(length(target) BETWEEN 1 AND 80),
        generation bigint NOT NULL CHECK(generation>0),
        body jsonb NOT NULL CHECK(jsonb_typeof(body)='object' AND octet_length(body::text)<=131072),
        digest text NOT NULL CHECK(digest ~ '^[a-f0-9]{64}$'),
        proof_mac text NOT NULL CHECK(proof_mac ~ '^[a-f0-9]{64}$'),
        PRIMARY KEY(workspace_id,principal_id,repository_id,target,generation),
        FOREIGN KEY(workspace_id,principal_id)
            REFERENCES workspace_memberships(workspace_id,principal_id),
        FOREIGN KEY(workspace_id,repository_id) REFERENCES repositories(workspace_id,id)
    )""",
    """CREATE TABLE workflow_memory_assessments (
        workspace_id uuid NOT NULL, principal_id uuid NOT NULL, revision_id uuid NOT NULL,
        target text NOT NULL CHECK(length(target) BETWEEN 1 AND 80),
        cache_sha256 text NOT NULL CHECK(cache_sha256 ~ '^[a-f0-9]{64}$'),
        body jsonb NOT NULL CHECK(jsonb_typeof(body)='object' AND octet_length(body::text)<=65536),
        digest text NOT NULL CHECK(digest ~ '^[a-f0-9]{64}$'),
        proof_mac text NOT NULL CHECK(proof_mac ~ '^[a-f0-9]{64}$'),
        PRIMARY KEY(workspace_id,principal_id,cache_sha256),
        FOREIGN KEY(workspace_id,principal_id,revision_id)
            REFERENCES workflow_memory_guards(workspace_id,principal_id,revision_id)
    )""",
    """CREATE INDEX workflow_assessment_target
        ON workflow_memory_assessments(workspace_id,principal_id,revision_id,target)""",
    *(
        f"""CREATE POLICY workflow_applicability_principal ON {table} AS RESTRICTIVE FOR ALL
            USING(principal_id=NULLIF(pg_catalog.current_setting('potbot.principal_id',true),'')::uuid)
            WITH CHECK(principal_id=NULLIF(pg_catalog.current_setting('potbot.principal_id',true),'')::uuid)
        """
        for table in WORKSPACE_TABLES
    ),
    """CREATE POLICY workflow_revalidation_event_scope ON evidence_events AS RESTRICTIVE FOR ALL
        USING(event_type<>'workflow_memory_revalidation_requested' OR
              producer_id=pg_catalog.current_setting('potbot.principal_id',true))
        WITH CHECK(event_type<>'workflow_memory_revalidation_requested' OR
                   (producer_kind='human' AND
                    producer_id=pg_catalog.current_setting('potbot.principal_id',true)))
    """,
    """CREATE POLICY workflow_revalidation_outbox_scope ON outbox_jobs AS RESTRICTIVE FOR ALL
        USING(job_type<>'workflow_memory_revalidate' OR EXISTS (
            SELECT 1 FROM evidence_events e WHERE e.workspace_id=outbox_jobs.workspace_id
                AND e.id=outbox_jobs.event_id AND e.event_type='workflow_memory_revalidation_requested'))
        WITH CHECK(job_type<>'workflow_memory_revalidate' OR EXISTS (
            SELECT 1 FROM evidence_events e WHERE e.workspace_id=outbox_jobs.workspace_id
                AND e.id=outbox_jobs.event_id AND e.event_type='workflow_memory_revalidation_requested'))
    """,
)
