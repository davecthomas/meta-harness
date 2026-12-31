-- A preview is a read. Only explicit approval can start a run. Nothing here grants a repair.
CREATE TABLE planner.health_switch (
    id uuid PRIMARY KEY,
    prior_run uuid,
    rollback boolean NOT NULL,
    policy text NOT NULL,
    digest text NOT NULL,
    operator text NOT NULL,
    approved_at timestamptz NOT NULL,
    approved_cutoffs jsonb NOT NULL,
    counts jsonb NOT NULL,
    prepared_at timestamptz,
    applied_at timestamptz,
    applied_cutoffs jsonb
);

CREATE TABLE planner.health_disposition (
    run_id uuid NOT NULL REFERENCES planner.health_switch(id) ON DELETE CASCADE,
    source text NOT NULL,
    identity text NOT NULL,
    disposition jsonb NOT NULL,
    PRIMARY KEY (run_id, source, identity)
);
