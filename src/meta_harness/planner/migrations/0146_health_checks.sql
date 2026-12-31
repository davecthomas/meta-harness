-- A check that stops reporting must still be visible after its runs age out.
CREATE TABLE planner.health_check (
    service text NOT NULL,
    name text NOT NULL,
    interval_seconds double precision NOT NULL CHECK (interval_seconds > 0),
    timeout_seconds double precision NOT NULL CHECK (timeout_seconds > 0),
    expected_at timestamptz NOT NULL,
    first_run bigint NOT NULL,
    last_run bigint,
    started_at timestamptz,
    ended_at timestamptz,
    passed boolean,
    last_good_at timestamptz,
    failures bigint NOT NULL DEFAULT 0,
    PRIMARY KEY (service, name)
);

-- The id orders starts, even when two copies run the same check during a deploy.
-- No end means the check has not answered. Never count a canceled turn as a result.
-- History outlives a removed schedule. A new schedule starts at its own first_run.
CREATE TABLE planner.health_check_run (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service text NOT NULL,
    name text NOT NULL,
    interval_seconds double precision NOT NULL,
    timeout_seconds double precision NOT NULL,
    started_at timestamptz NOT NULL,
    ended_at timestamptz,
    received_at timestamptz,
    passed boolean,
    deadline timestamptz,
    missed bigint
);
CREATE INDEX health_check_run_age ON planner.health_check_run (started_at);
