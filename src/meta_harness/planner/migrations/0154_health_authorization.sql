-- An answer belongs to the decision that sent the request, even after expiry.
-- Reserve the step before calling the tracker. Never hold the decision lock over I/O.
CREATE TABLE planner.health_tracker_step (
    generation text NOT NULL,
    scoped_key text NOT NULL,
    episode uuid NOT NULL,
    revision bigint NOT NULL,
    action text NOT NULL,
    target text NOT NULL,
    step text NOT NULL,
    state text NOT NULL CHECK (state IN ('pending', 'done', 'failed')),
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    PRIMARY KEY (generation, scoped_key, episode, target, step)
);
CREATE INDEX health_tracker_retry ON planner.health_tracker_step (step, target) WHERE state = 'failed';
