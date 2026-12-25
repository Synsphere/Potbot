"""Append-only human investigation opinions for immutable steering correction cases."""

WORKSPACE_TABLES = ("reasoning_correction_reviews",)
APPEND_ONLY_TABLES = WORKSPACE_TABLES

MIGRATION_STATEMENTS = (
    """CREATE TABLE reasoning_correction_reviews (
        workspace_id uuid NOT NULL,
        run_id uuid NOT NULL,
        case_id text NOT NULL CHECK(case_id ~ '^[0-9a-f]{64}$'),
        steering_id text NOT NULL CHECK(steering_id ~ '^[0-9a-f]{64}$'),
        review_id text NOT NULL CHECK(length(review_id) BETWEEN 1 AND 128),
        revision bigint NOT NULL CHECK(revision > 0),
        reviewer_principal_id uuid NOT NULL,
        verdict text NOT NULL CHECK(verdict IN ('reviewer_concludes_fault','reviewer_rejects_fault','inconclusive')),
        target_sequence bigint,
        target_event_type text,
        target_event_subject text,
        target_event_sha256 text CHECK(target_event_sha256 IS NULL OR target_event_sha256 ~ '^[0-9a-f]{64}$'),
        review_note text NOT NULL CHECK(octet_length(review_note) BETWEEN 1 AND 2048),
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        PRIMARY KEY(workspace_id,run_id,case_id,revision),
        UNIQUE(workspace_id,run_id,case_id,review_id),
        FOREIGN KEY(workspace_id,run_id,steering_id)
            REFERENCES reasoning_runtime_steering(workspace_id,run_id,id),
        FOREIGN KEY(workspace_id,reviewer_principal_id)
            REFERENCES workspace_memberships(workspace_id,principal_id),
        FOREIGN KEY(workspace_id,run_id,target_sequence)
            REFERENCES reasoning_runtime_events(workspace_id,run_id,sequence),
        CHECK(verdict<>'reviewer_concludes_fault' OR target_sequence IS NOT NULL),
        CHECK((target_sequence IS NULL)=(target_event_sha256 IS NULL)),
        CHECK((target_sequence IS NULL)=(target_event_type IS NULL)),
        CHECK((target_sequence IS NULL)=(target_event_subject IS NULL))
    )""",
    "CREATE INDEX reasoning_correction_reviews_latest ON reasoning_correction_reviews(workspace_id,run_id,case_id,revision DESC)",
    """CREATE FUNCTION reasoning_correction_review_bind() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE study jsonb; event_row reasoning_runtime_events%ROWTYPE; latest bigint;
    BEGIN
      IF NEW.reviewer_principal_id IS DISTINCT FROM NULLIF(pg_catalog.current_setting('potbot.principal_id',true),'')::uuid THEN
        RAISE EXCEPTION 'reviewer must be the authenticated principal';
      END IF;
      SELECT c.value->'case_study' INTO study
        FROM reasoning_runtime_steering s, jsonb_array_elements(s.components) c(value)
        WHERE s.workspace_id=NEW.workspace_id AND s.run_id=NEW.run_id AND s.id=NEW.steering_id
          AND c.value->'case_study'->>'id'=NEW.case_id;
      IF study IS NULL OR study->>'status'<>'pending_investigation' THEN
        RAISE EXCEPTION 'correction case source is unavailable';
      END IF;
      SELECT COALESCE(max(revision),0) INTO latest FROM reasoning_correction_reviews
        WHERE workspace_id=NEW.workspace_id AND run_id=NEW.run_id AND case_id=NEW.case_id;
      IF NEW.revision<>latest+1 THEN RAISE EXCEPTION 'review revision is not consecutive'; END IF;
      IF NEW.target_sequence IS NOT NULL THEN
        IF NEW.target_sequence<1 OR NEW.target_sequence>(study->>'observed_event_sequence')::bigint THEN
          RAISE EXCEPTION 'target must precede or equal the observed correction checkpoint';
        END IF;
        SELECT * INTO event_row FROM reasoning_runtime_events WHERE workspace_id=NEW.workspace_id
          AND run_id=NEW.run_id AND sequence=NEW.target_sequence;
        IF NOT FOUND OR event_row.type NOT IN ('node.completed','node.rejected','branch.assessed','branch.pruned','branch.reopened','steering.responded')
            OR NULLIF(event_row.data->>'subject','') IS NULL THEN
          RAISE EXCEPTION 'target must be a committed reasoning decision event';
        END IF;
        NEW.target_event_type=event_row.type;
        NEW.target_event_subject=event_row.data->>'subject';
        NEW.target_event_sha256=encode(sha256(convert_to(event_row.data::text,'UTF8')),'hex');
      ELSE
        NEW.target_event_type=NULL;
        NEW.target_event_subject=NULL;
        NEW.target_event_sha256=NULL;
      END IF;
      RETURN NEW;
    END $$""",
    "CREATE TRIGGER reasoning_correction_review_bind BEFORE INSERT ON reasoning_correction_reviews FOR EACH ROW EXECUTE FUNCTION reasoning_correction_review_bind()",
)
