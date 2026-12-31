-- Keep every part, even when the card shows only the last issue filed.
CREATE TABLE planner.health_repair_issue (
    ref text PRIMARY KEY,
    generation text NOT NULL,
    scoped_key text NOT NULL,
    episode uuid NOT NULL,
    revision bigint NOT NULL CHECK (revision > 0),
    policy_version integer NOT NULL
);

-- A planning task can cover more than one verified issue.
CREATE TABLE planner.health_repair_task (
    task_id text PRIMARY KEY,
    refs text[] NOT NULL CHECK (cardinality(refs) > 0)
);

-- One claim per dispatch, never reused. Only a confirmed non-start frees the attempt.
CREATE TABLE planner.health_start (
    claim uuid PRIMARY KEY,
    task_id text NOT NULL REFERENCES planner.health_repair_task,
    attempt integer NOT NULL CHECK (attempt >= 0),
    task_revision bigint NOT NULL,
    workflow_id text NOT NULL,
    decisions jsonb NOT NULL,
    state text NOT NULL CHECK (state IN ('intent', 'sending', 'accepted', 'absent')),
    claimed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    sent_at timestamptz,
    settled_at timestamptz
);
CREATE UNIQUE INDEX health_one_start ON planner.health_start (task_id, attempt) WHERE state <> 'absent';
CREATE UNIQUE INDEX health_unsettled ON planner.health_start (task_id) WHERE state IN ('intent', 'sending');
