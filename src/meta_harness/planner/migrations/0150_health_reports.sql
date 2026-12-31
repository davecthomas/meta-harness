-- The live reader claims health_observation before changing a card. The comparison
-- must neither claim that receipt nor depend on when the live sweep runs.
CREATE TABLE planner.health_report (
    position bigint PRIMARY KEY,
    observation_id uuid UNIQUE NOT NULL,
    source_id text NOT NULL,
    scoped_key text NOT NULL,
    signature text NOT NULL,
    kind text NOT NULL,
    first_at timestamptz NOT NULL,
    last_at timestamptz NOT NULL,
    occurrences integer NOT NULL,
    operations jsonb,
    fix_at text,
    eligible boolean NOT NULL,
    monitoring boolean NOT NULL,
    reported_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL
);
CREATE INDEX health_report_last ON planner.health_report (last_at);

-- A null process records an unreadable event. It proves a gap, never a heartbeat.
CREATE TABLE planner.health_report_interval (
    position bigint PRIMARY KEY,
    source_id text NOT NULL,
    process_id uuid,
    since timestamptz NOT NULL,
    through timestamptz NOT NULL,
    observations uuid[] NOT NULL,
    incomplete boolean NOT NULL,
    stopped boolean NOT NULL,
    reported_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL
);
CREATE INDEX health_report_through ON planner.health_report_interval (through);
CREATE INDEX health_report_process ON planner.health_report_interval (source_id, process_id, since, through, position);

-- A second position revisits lower positions that may have committed late.
CREATE TABLE planner.health_report_reader (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    position bigint NOT NULL DEFAULT 0,
    revisit bigint NOT NULL DEFAULT 0,
    checked_at timestamptz,
    caught_up boolean NOT NULL DEFAULT false
);
INSERT INTO planner.health_report_reader DEFAULT VALUES;
