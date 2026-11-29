"""Immutable workflow memory candidates and decisions on sealed Syn subjects."""

WORKSPACE_TABLES = (
    "object_memory_graphs",
    "memory_items",
    "memory_revisions",
    "memory_admissions",
)
APPEND_ONLY_TABLES = WORKSPACE_TABLES

MIGRATION_STATEMENTS = (
    """CREATE TABLE object_memory_graphs (
        workspace_id uuid NOT NULL, id uuid NOT NULL, principal_id uuid NOT NULL,
        namespace_id uuid NOT NULL, owner_ref text NOT NULL,
        PRIMARY KEY(workspace_id,id),
        UNIQUE(workspace_id,namespace_id,owner_ref),
        UNIQUE(workspace_id,principal_id,id),
        FOREIGN KEY(workspace_id,namespace_id) REFERENCES syn_namespaces(workspace_id,id),
        FOREIGN KEY(workspace_id,principal_id) REFERENCES workspace_memberships(workspace_id,principal_id)
    )""",
    """CREATE TABLE memory_items (
        workspace_id uuid NOT NULL, id uuid NOT NULL, principal_id uuid NOT NULL,
        graph_id uuid NOT NULL,
        item_key text NOT NULL CHECK(item_key ~ '^[a-z0-9]+(-[a-z0-9]+)*$' AND length(item_key)<=80),
        PRIMARY KEY(workspace_id,id),
        UNIQUE(workspace_id,graph_id,item_key),
        UNIQUE(workspace_id,principal_id,id),
        FOREIGN KEY(workspace_id,principal_id,graph_id)
            REFERENCES object_memory_graphs(workspace_id,principal_id,id)
    )""",
    """CREATE TABLE memory_revisions (
        workspace_id uuid NOT NULL, id uuid NOT NULL, principal_id uuid NOT NULL,
        item_id uuid NOT NULL, workflow_graph_id uuid NOT NULL, snapshot_id uuid NOT NULL,
        source_object_ref text, source_type_ref text, expected_head uuid,
        review_sha256 text NOT NULL CHECK(review_sha256 ~ '^[a-f0-9]{64}$'),
        ember jsonb NOT NULL CHECK(jsonb_typeof(ember)='object' AND octet_length(ember::text)<=262144),
        proposal_sha256 text NOT NULL CHECK(proposal_sha256 ~ '^[a-f0-9]{64}$'),
        proof_mac text NOT NULL CHECK(proof_mac ~ '^[a-f0-9]{64}$'),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(workspace_id,id),
        UNIQUE(workspace_id,principal_id,item_id,id),
        CHECK(num_nonnulls(source_object_ref,source_type_ref)=1),
        FOREIGN KEY(workspace_id,principal_id,item_id)
            REFERENCES memory_items(workspace_id,principal_id,id),
        FOREIGN KEY(workspace_id,principal_id,item_id,expected_head)
            REFERENCES memory_revisions(workspace_id,principal_id,item_id,id),
        FOREIGN KEY(workspace_id,workflow_graph_id) REFERENCES atomic_graph_runs(workspace_id,id),
        FOREIGN KEY(workspace_id,snapshot_id) REFERENCES syn_snapshot_seals(workspace_id,snapshot_id),
        FOREIGN KEY(workspace_id,snapshot_id,source_object_ref)
            REFERENCES syn_objects(workspace_id,snapshot_id,ref),
        FOREIGN KEY(workspace_id,snapshot_id,source_type_ref)
            REFERENCES syn_types(workspace_id,snapshot_id,ref)
    )""",
    """CREATE TABLE memory_admissions (
        workspace_id uuid NOT NULL, principal_id uuid NOT NULL,
        item_id uuid NOT NULL, revision_id uuid NOT NULL, observed_head uuid,
        decision text NOT NULL CHECK(decision IN ('accepted','rejected','conflict')),
        generation bigint, event_id uuid, outbox_id uuid,
        proposal_sha256 text NOT NULL CHECK(proposal_sha256 ~ '^[a-f0-9]{64}$'),
        proof_mac text NOT NULL CHECK(proof_mac ~ '^[a-f0-9]{64}$'),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(workspace_id,revision_id),
        CHECK((decision='accepted' AND generation IS NOT NULL AND generation>0
                  AND event_id IS NOT NULL AND outbox_id IS NOT NULL)
              OR (decision<>'accepted' AND generation IS NULL AND event_id IS NULL AND outbox_id IS NULL)),
        FOREIGN KEY(workspace_id,principal_id,item_id,revision_id)
            REFERENCES memory_revisions(workspace_id,principal_id,item_id,id),
        FOREIGN KEY(workspace_id,principal_id,item_id,observed_head)
            REFERENCES memory_revisions(workspace_id,principal_id,item_id,id),
        FOREIGN KEY(workspace_id,event_id) REFERENCES evidence_events(workspace_id,id),
        FOREIGN KEY(workspace_id,outbox_id) REFERENCES outbox_jobs(workspace_id,id)
    )""",
    """CREATE UNIQUE INDEX memory_accepted_generation
        ON memory_admissions(workspace_id,item_id,generation) WHERE decision='accepted'""",
    *(
        f"""CREATE POLICY memory_principal_scope ON {table} AS RESTRICTIVE FOR ALL
        USING(principal_id=NULLIF(pg_catalog.current_setting('potbot.principal_id',true),'')::uuid)
        WITH CHECK(principal_id=NULLIF(pg_catalog.current_setting('potbot.principal_id',true),'')::uuid)
    """
        for table in WORKSPACE_TABLES
    ),
    """CREATE POLICY memory_event_scope ON evidence_events AS RESTRICTIVE FOR ALL
        USING(event_type<>'workflow_memory_admitted' OR
              producer_id=pg_catalog.current_setting('potbot.principal_id',true))
        WITH CHECK(event_type<>'workflow_memory_admitted' OR
                   (producer_kind='human' AND
                    producer_id=pg_catalog.current_setting('potbot.principal_id',true)))
    """,
    """CREATE POLICY memory_outbox_scope ON outbox_jobs AS RESTRICTIVE FOR ALL
        USING(job_type<>'workflow_memory_head_changed' OR EXISTS (
            SELECT 1 FROM evidence_events e WHERE e.workspace_id=outbox_jobs.workspace_id
                AND e.id=outbox_jobs.event_id AND e.event_type='workflow_memory_admitted'))
        WITH CHECK(job_type<>'workflow_memory_head_changed' OR EXISTS (
            SELECT 1 FROM evidence_events e WHERE e.workspace_id=outbox_jobs.workspace_id
                AND e.id=outbox_jobs.event_id AND e.event_type='workflow_memory_admitted'))
    """,
)
