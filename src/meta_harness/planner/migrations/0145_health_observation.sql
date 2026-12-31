-- One receipt per service_problem v7 batch. A retry can have a different event position.
-- Keep it as long as the newest occurrence can still count, even if a signature moves.
CREATE TABLE planner.health_observation (
    observation_id uuid PRIMARY KEY,
    source_id text NOT NULL,
    scoped_key text NOT NULL,
    final_attempt integer,
    position bigint NOT NULL,
    first_at timestamptz NOT NULL,
    last_at timestamptz NOT NULL,
    reported_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL
);
CREATE INDEX health_observation_last_at ON planner.health_observation (last_at);

-- The latest exception and the latest message can come from different reports.
ALTER TABLE planner.health_problem ADD COLUMN frames_at timestamptz;

-- A legacy batch may span a restart. Its send time bounds the batch but proves no occurrence.
ALTER TABLE planner.health_sighting ADD COLUMN held_through timestamptz;
