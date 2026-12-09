-- Stability judgement for the ordered grade handoff (Solo-BingwuYear-11).
-- One assessment per run; retries and refreshes upsert the same row instead of
-- creating additional handoffs.

CREATE TABLE IF NOT EXISTS handoff_assessments (
    run_id uuid PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    batch_name text NOT NULL,
    status text NOT NULL CHECK (status IN ('stable', 'inverted')),
    resolution_status text NOT NULL DEFAULT 'open'
        CHECK (resolution_status IN ('stable', 'open', 'resolved')),
    verdict jsonb NOT NULL,
    resolution jsonb NOT NULL DEFAULT '{}'::jsonb,
    adjudication jsonb,
    assessed_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS handoff_items (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    record_id text NOT NULL,
    ordinal integer NOT NULL,
    original_grade text NOT NULL,
    original_level integer NOT NULL,
    original_code text NOT NULL,
    original_vector jsonb NOT NULL,
    stitch_minutes integer NOT NULL,
    tour_gap_days integer NOT NULL,
    review boolean NOT NULL,
    stability_flag text NOT NULL CHECK (stability_flag IN ('aligned', 'inverted')),
    inversion_pair text,
    calibrated_level integer NOT NULL,
    disposition text NOT NULL DEFAULT 'pending'
        CHECK (disposition IN ('pending', 'exclude', 'regrade', 'keep')),
    resolved_grade text,
    resolved_level integer,
    regrade_basis jsonb,
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, record_id)
);

CREATE INDEX IF NOT EXISTS handoff_items_run_order ON handoff_items (run_id, ordinal);
CREATE INDEX IF NOT EXISTS handoff_items_run_flag ON handoff_items (run_id, stability_flag);
CREATE INDEX IF NOT EXISTS handoff_items_run_disposition ON handoff_items (run_id, disposition);
CREATE INDEX IF NOT EXISTS handoff_assessments_dataset ON handoff_assessments (dataset_id, assessed_at DESC);

-- Frozen, already-issued handoffs.  A run has at most one issue; retrying the
-- issue call returns the same row.  Late arrivals never mutate these snapshots.
CREATE TABLE IF NOT EXISTS handoff_issues (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    scope_key text NOT NULL,
    idempotency_key text NOT NULL,
    status text NOT NULL DEFAULT 'issued' CHECK (status = 'issued'),
    payload jsonb NOT NULL,
    item_count integer NOT NULL CHECK (item_count >= 0),
    excluded_count integer NOT NULL DEFAULT 0 CHECK (excluded_count >= 0),
    regraded_count integer NOT NULL DEFAULT 0 CHECK (regraded_count >= 0),
    issued_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id),
    UNIQUE (scope_key, idempotency_key)
);

CREATE INDEX IF NOT EXISTS handoff_issues_dataset ON handoff_issues (dataset_id, created_at DESC);

-- Late-arriving observation batches appended to an existing intake.  The
-- arrival key makes retries idempotent: the same key replays the same result.
CREATE TABLE IF NOT EXISTS late_arrivals (
    id uuid PRIMARY KEY,
    dataset_id uuid NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    arrival_key text NOT NULL,
    incoming_sha256 char(64) NOT NULL,
    added_count integer NOT NULL CHECK (added_count >= 1),
    result jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (dataset_id, arrival_key)
);
