-- Each probe belongs to the planner that received this response header, not just any GET /health.
CREATE TABLE planner.health_edge_probe (
    slot timestamptz PRIMARY KEY,
    sent_at timestamptz NOT NULL,
    observation text UNIQUE
);

-- Keep only the allowlisted fields of both feeds. The two IDs come from different namespaces.
CREATE TABLE planner.health_edge_record (
    measured boolean NOT NULL,
    identity text NOT NULL,
    revision text NOT NULL,
    trace text NOT NULL,
    occurred_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL,
    facts jsonb NOT NULL,
    matched boolean NOT NULL DEFAULT false,
    failed boolean NOT NULL DEFAULT false,
    conflict boolean NOT NULL DEFAULT false,
    changed boolean NOT NULL DEFAULT true,
    PRIMARY KEY (measured, identity)
);
CREATE INDEX health_edge_pair ON planner.health_edge_record (revision, trace);
CREATE INDEX health_edge_time ON planner.health_edge_record (occurred_at);
CREATE INDEX health_edge_unmatched ON planner.health_edge_record (occurred_at) WHERE NOT matched;
CREATE INDEX health_edge_changed ON planner.health_edge_record (occurred_at) WHERE changed;
CREATE INDEX health_edge_failed ON planner.health_edge_record (occurred_at) WHERE measured AND failed;

-- Replacement totals, not deltas. A late record or a corrected deploy window can revise a minute.
CREATE TABLE planner.health_edge_minute (
    minute timestamptz NOT NULL,
    route text NOT NULL,
    totals jsonb NOT NULL,
    revision bigint NOT NULL DEFAULT 1,
    PRIMARY KEY (minute, route)
);
CREATE TABLE planner.health_edge_cursor (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    started timestamptz NOT NULL,
    checked timestamptz,
    failed_at timestamptz,
    windows jsonb NOT NULL DEFAULT '[]',
    boundary jsonb
);
CREATE TABLE planner.health_edge_pending (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event jsonb NOT NULL
);
