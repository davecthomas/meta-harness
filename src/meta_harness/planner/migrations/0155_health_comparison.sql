-- One span per distinct answer, not a copy of every problem on every pass.
CREATE TABLE planner.health_comparison (
    generation text NOT NULL,
    started_at timestamptz NOT NULL,
    sampled_at timestamptz NOT NULL,
    complete boolean NOT NULL,
    facts jsonb NOT NULL,
    PRIMARY KEY (generation, started_at)
);
CREATE INDEX health_comparison_age ON planner.health_comparison (sampled_at);

-- A gap freezes the last complete boundary. Never resume the same follow-up after it.
CREATE TABLE planner.health_followup (
    episode uuid PRIMARY KEY,
    generation text NOT NULL,
    scope text NOT NULL,
    version integer NOT NULL,
    kind text NOT NULL,
    expired_at timestamptz NOT NULL,
    through_at timestamptz NOT NULL,
    returned_at timestamptz,
    edge_failure boolean NOT NULL DEFAULT false,
    next_failed boolean,
    finished boolean NOT NULL DEFAULT false
);
CREATE INDEX health_followup_open ON planner.health_followup (generation) WHERE NOT finished;
CREATE INDEX health_followup_age ON planner.health_followup (expired_at);
