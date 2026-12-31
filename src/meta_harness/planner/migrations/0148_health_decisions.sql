-- The live readers keep using the old policy during comparison. No timestamp switches policies.
CREATE TABLE planner.health_generation (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    live text NOT NULL DEFAULT 'legacy',
    completed_at timestamptz,
    reader_at timestamptz,
    delivery_ok boolean NOT NULL DEFAULT false,
    complete_since timestamptz
);
INSERT INTO planner.health_generation DEFAULT VALUES;

-- A complete owner snapshot replaces the previous one. A failed read never releases a block.
CREATE TABLE planner.health_owner_snapshot (
    source text PRIMARY KEY,
    checked_at timestamptz NOT NULL,
    facts jsonb NOT NULL,
    failed_at timestamptz
);

CREATE TABLE planner.health_decision (
    generation text NOT NULL,
    scoped_key text NOT NULL,
    episode uuid NOT NULL,
    revision bigint NOT NULL CHECK (revision > 0),
    evaluated_at timestamptz NOT NULL,
    valid_until timestamptz NOT NULL,
    expired_at timestamptz,
    record jsonb NOT NULL,
    inputs jsonb NOT NULL,
    PRIMARY KEY (generation, scoped_key)
);

-- Keep transitions, not one copy of the evidence per minute. Trial transitions are never delivered.
CREATE TABLE planner.health_transition (
    generation text NOT NULL,
    scoped_key text NOT NULL,
    episode uuid NOT NULL,
    revision bigint NOT NULL,
    occurred_at timestamptz NOT NULL,
    kind text NOT NULL,
    source text NOT NULL,
    version integer NOT NULL,
    status text NOT NULL,
    priority text,
    reason text NOT NULL,
    action text,
    owner text,
    prior_ask text,
    pending boolean NOT NULL,
    PRIMARY KEY (generation, scoped_key, revision)
);
CREATE INDEX health_transition_history ON planner.health_transition (occurred_at);
CREATE INDEX health_transition_delivery ON planner.health_transition (generation, occurred_at) WHERE pending;

-- Read receipts in planner.inbox_read use a per-recipient key derived from this notice.
CREATE TABLE planner.health_notice (
    generation text NOT NULL,
    scoped_key text NOT NULL,
    episode uuid NOT NULL,
    action text NOT NULL,
    peak text NOT NULL,
    occurred_at timestamptz NOT NULL,
    PRIMARY KEY (episode, action, peak)
);
CREATE INDEX health_notice_recency ON planner.health_notice (occurred_at);
