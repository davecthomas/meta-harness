-- A settings report keeps its occurrence time and position across repeated collections.
-- GitHub reads and failed attempts use position zero. NULL facts mean no answer.
CREATE TABLE planner.health_setup (
    source text NOT NULL,
    checked_at timestamptz NOT NULL,
    position bigint NOT NULL,
    received_at timestamptz NOT NULL,
    facts jsonb,
    PRIMARY KEY (source, checked_at, position)
);
CREATE INDEX health_setup_age ON planner.health_setup (checked_at);
