-- A change to a repo's workflow files that a task's run made, kept before anything is pushed. GitHub runs a pushed
-- workflow with the repo's secrets before anyone reviews it, so a person approves the change first. digest names
-- the exact files (their paths, modes and contents): an approval is for that change and no other.

CREATE TABLE workflow_change (
    task_id text NOT NULL,
    digest text NOT NULL,
    run_id text NOT NULL,
    files jsonb NOT NULL DEFAULT '[]',
    diff text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    approved_by text,
    approved_at timestamptz,
    PRIMARY KEY (task_id, digest)
);
