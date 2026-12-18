"""70. Bind a bounded model rollout to one accepted workflow step and assessment."""

WORKSPACE_TABLES = ("workflow_route_bindings", "workflow_route_promotions")
APPEND_ONLY_TABLES = WORKSPACE_TABLES

MIGRATION_STATEMENTS = (
    """CREATE TABLE workflow_route_bindings (
        workspace_id uuid NOT NULL, principal_id uuid NOT NULL, canary_id uuid NOT NULL,
        repository_id uuid NOT NULL, item_id uuid NOT NULL, revision_id uuid NOT NULL,
        target text NOT NULL, cache_sha256 text NOT NULL,
        body jsonb NOT NULL CHECK(jsonb_typeof(body)='object' AND octet_length(body::text)<=32768),
        digest text NOT NULL CHECK(digest ~ '^[0-9a-f]{64}$'),
        proof_mac text NOT NULL CHECK(proof_mac ~ '^[0-9a-f]{64}$'),
        PRIMARY KEY(workspace_id,canary_id),
        FOREIGN KEY(workspace_id,canary_id) REFERENCES model_route_canaries(workspace_id,id),
        FOREIGN KEY(workspace_id,principal_id,item_id,revision_id)
            REFERENCES memory_revisions(workspace_id,principal_id,item_id,id),
        FOREIGN KEY(workspace_id,principal_id,cache_sha256)
            REFERENCES workflow_memory_assessments(workspace_id,principal_id,cache_sha256),
        FOREIGN KEY(workspace_id,repository_id) REFERENCES repositories(workspace_id,id)
    )""",
    """CREATE TABLE workflow_route_promotions (
        workspace_id uuid NOT NULL, principal_id uuid NOT NULL, canary_id uuid NOT NULL,
        body jsonb NOT NULL CHECK(jsonb_typeof(body)='object' AND octet_length(body::text)<=32768),
        digest text NOT NULL CHECK(digest ~ '^[0-9a-f]{64}$'),
        proof_mac text NOT NULL CHECK(proof_mac ~ '^[0-9a-f]{64}$'),
        PRIMARY KEY(workspace_id,canary_id),
        FOREIGN KEY(workspace_id,canary_id) REFERENCES workflow_route_bindings(workspace_id,canary_id)
    )""",
    *(
        f"""CREATE POLICY workflow_route_owner ON {table} AS RESTRICTIVE FOR ALL
           USING(principal_id=NULLIF(current_setting('potbot.principal_id',true),'')::uuid)
           WITH CHECK(principal_id=NULLIF(current_setting('potbot.principal_id',true),'')::uuid)"""
        for table in WORKSPACE_TABLES
    ),
    # Coordinate new append-only generations with the last possible-dispatch check.
    # Locking an old observation row cannot prevent an insert of a newer observation.
    """CREATE FUNCTION workflow_route_lock(w uuid, owner_id uuid) RETURNS void LANGUAGE sql AS $$
       SELECT pg_advisory_xact_lock(hashtextextended(w::text||'/workflow-route/'||owner_id::text,0))
    $$""",
    """CREATE FUNCTION workflow_route_change() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      PERFORM workflow_route_lock(NEW.workspace_id,NEW.principal_id);
      RETURN NEW;
    END $$""",
    *(
        f"""CREATE TRIGGER workflow_route_change BEFORE INSERT ON {table}
          FOR EACH ROW EXECUTE FUNCTION workflow_route_change()"""
        for table in ("memory_admissions", "workflow_memory_targets")
    ),
    """CREATE FUNCTION workflow_route_source_current(b workflow_route_bindings)
        RETURNS boolean LANGUAGE plpgsql AS $$
    BEGIN
      PERFORM workflow_route_lock(b.workspace_id,b.principal_id);
      RETURN EXISTS (
        SELECT 1 FROM memory_admissions h
        JOIN memory_revisions r ON r.workspace_id=h.workspace_id AND r.id=h.revision_id
        JOIN atomic_graph_runs g ON g.workspace_id=r.workspace_id AND g.id=r.workflow_graph_id
        JOIN workflow_memory_assessments a ON a.workspace_id=h.workspace_id
          AND a.principal_id=h.principal_id AND a.revision_id=h.revision_id
        JOIN LATERAL (SELECT t.body FROM workflow_memory_targets t
          WHERE t.workspace_id=b.workspace_id AND t.principal_id=b.principal_id
            AND t.repository_id=b.repository_id AND t.target=b.target
          ORDER BY generation DESC LIMIT 1) t ON true
        WHERE h.workspace_id=b.workspace_id AND h.principal_id=b.principal_id
          AND h.item_id=b.item_id AND h.revision_id=b.revision_id AND h.decision='accepted'
          AND h.proposal_sha256=b.body->>'proposal_sha256'
          AND NOT EXISTS (SELECT 1 FROM memory_admissions newer WHERE newer.workspace_id=h.workspace_id
            AND newer.principal_id=h.principal_id AND newer.item_id=h.item_id
            AND newer.decision='accepted' AND newer.generation>h.generation)
          AND g.state='active' AND g.principal_id=h.principal_id
          AND a.target=b.target AND a.cache_sha256=b.cache_sha256
          AND a.body->>'repository_id'=b.repository_id::text AND a.body->>'status'='applicable'
          AND a.body->'pins'=t.body->'manifest'->'pins'
          AND (t.body->'versions') @> (b.body->'versions')
          AND (b.body->'versions') @> (a.body->'versions')
      );
    END $$""",
    # Preserve the exact legacy policy, review, time and rollback checks. The
    # original decision, check, launch and dispatch triggers all call this gate.
    "ALTER FUNCTION model_route_canary_current(model_route_canaries) RENAME TO model_route_window_current",
    """CREATE FUNCTION model_route_canary_current(c model_route_canaries)
        RETURNS boolean LANGUAGE plpgsql AS $$
    DECLARE b workflow_route_bindings%ROWTYPE;
    BEGIN
      IF NOT model_route_window_current(c) THEN RETURN false; END IF;
      SELECT * INTO b FROM workflow_route_bindings WHERE workspace_id=c.workspace_id AND canary_id=c.id;
      IF NOT FOUND THEN RETURN true; END IF;
      RETURN workflow_route_source_current(b) AND EXISTS (
        SELECT 1 FROM model_route_canaries live WHERE live.workspace_id=c.workspace_id AND live.id=c.id
          AND live.rolled_back_at IS NULL AND model_route_window_current(live));
    END $$""",
    """CREATE FUNCTION workflow_route_bind() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE c model_route_canaries%ROWTYPE;
    BEGIN
      SELECT * INTO c FROM model_route_canaries WHERE workspace_id=NEW.workspace_id AND id=NEW.canary_id;
      IF NOT FOUND OR c.principal_id<>NEW.principal_id OR NOT model_route_window_current(c)
        OR NOT workflow_route_source_current(NEW)
        OR EXISTS (SELECT 1 FROM model_route_canary_allocations
                   WHERE workspace_id=c.workspace_id AND canary_id=c.id)
        OR NEW.body->>'repository_id' IS DISTINCT FROM NEW.repository_id::text
        OR NEW.body->'contract'->>'item_id' IS DISTINCT FROM NEW.item_id::text
        OR NEW.body->'contract'->>'revision_id' IS DISTINCT FROM NEW.revision_id::text
        OR NEW.body->'contract'->>'target' IS DISTINCT FROM NEW.target
        OR NEW.body->'contract'->>'assessment_sha256' IS DISTINCT FROM NEW.cache_sha256
        OR COALESCE((NEW.body->'contract'->>'max_promoted_allocations')::int,0) NOT BETWEEN 1 AND 100 THEN
        RAISE EXCEPTION 'workflow route requires current evidence and an unused canary' USING ERRCODE='55000';
      END IF;
      RETURN NEW;
    END $$""",
    """CREATE TRIGGER workflow_route_bind BEFORE INSERT ON workflow_route_bindings
       FOR EACH ROW EXECUTE FUNCTION workflow_route_bind()""",
    """CREATE FUNCTION workflow_route_promote() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE c model_route_canaries%ROWTYPE; b workflow_route_bindings%ROWTYPE;
    BEGIN
      SELECT * INTO c FROM model_route_canaries WHERE workspace_id=NEW.workspace_id AND id=NEW.canary_id;
      SELECT * INTO b FROM workflow_route_bindings WHERE workspace_id=NEW.workspace_id AND canary_id=NEW.canary_id;
      IF NOT FOUND OR b.principal_id<>NEW.principal_id OR NOT model_route_canary_current(c)
        OR NEW.body->>'binding_sha256' IS DISTINCT FROM b.digest
        OR c.max_candidate_allocations<>(
          SELECT count(*) FROM model_route_canary_allocations a
          JOIN model_route_decisions d ON d.workspace_id=a.workspace_id AND d.policy_id=a.policy_id
            AND d.allocation_key=a.decision_key
          JOIN model_route_outcome_reviews v ON v.workspace_id=d.workspace_id AND v.decision_id=d.id
          WHERE a.workspace_id=c.workspace_id AND a.canary_id=c.id AND a.policy_id=c.candidate_id
            AND v.verdict='acceptable' AND v.evaluator_revision=b.body->'contract'->>'evaluator_revision'
        ) THEN
        RAISE EXCEPTION 'workflow promotion requires the reviewed canary sample' USING ERRCODE='55000';
      END IF;
      RETURN NEW;
    END $$""",
    """CREATE TRIGGER workflow_route_promote BEFORE INSERT ON workflow_route_promotions
       FOR EACH ROW EXECUTE FUNCTION workflow_route_promote()""",
    "ALTER FUNCTION model_route_canary_choice(model_route_canaries,text) RENAME TO model_route_canary_sample",
    """CREATE FUNCTION model_route_canary_choice(c model_route_canaries, allocation text)
        RETURNS uuid LANGUAGE plpgsql AS $$
    DECLARE extra integer;
    BEGIN
      PERFORM model_route_lock(c.workspace_id,c.candidate_id);
      SELECT (b.body->'contract'->>'max_promoted_allocations')::int INTO extra
        FROM workflow_route_bindings b JOIN workflow_route_promotions p USING(workspace_id,canary_id)
        WHERE b.workspace_id=c.workspace_id AND b.canary_id=c.id;
      IF NOT FOUND THEN RETURN model_route_canary_sample(c,allocation); END IF;
      IF extra BETWEEN 1 AND 100 AND model_route_canary_current(c)
        AND (SELECT count(*) FROM model_route_canary_allocations WHERE workspace_id=c.workspace_id
          AND canary_id=c.id AND policy_id=c.candidate_id)<c.max_candidate_allocations+extra THEN
        RETURN c.candidate_id;
      END IF;
      RETURN c.baseline_id;
    END $$""",
    """CREATE FUNCTION workflow_route_episode() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF EXISTS (SELECT 1 FROM model_route_canaries c JOIN workflow_route_bindings b
          ON b.workspace_id=c.workspace_id AND b.canary_id=c.id
          WHERE c.workspace_id=NEW.workspace_id AND c.candidate_id=NEW.policy_id
          AND NOT EXISTS (SELECT 1 FROM episodes e WHERE e.workspace_id=c.workspace_id
            AND e.id=NEW.episode_id AND e.repository_id=b.repository_id)) THEN
        RAISE EXCEPTION 'workflow route belongs to a different repository' USING ERRCODE='55000';
      END IF;
      RETURN NEW;
    END $$""",
    """CREATE TRIGGER workflow_route_episode BEFORE INSERT ON model_route_decisions
       FOR EACH ROW EXECUTE FUNCTION workflow_route_episode()""",
)
