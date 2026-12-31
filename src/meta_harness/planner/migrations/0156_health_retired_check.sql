-- Distinguish a check its owner removed from a check that stopped reporting.
CREATE TABLE planner.health_retired_check (
    service text NOT NULL,
    name text NOT NULL,
    retired_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (service, name)
);
