-- How the code host's own checks stand on each commit of a base branch that Muxxy looked at, and what it is doing
-- about a failed one (run_service/base_repair.py). The row looked at last is the base's newest commit. A row is
-- 'watched' while only the task that merged the commit waits on its checks, then running, rerunning, failed or
-- healthy. task_id: the task that merged the commit, which fixes what its own merge broke.

CREATE TABLE base_repair (
    repo text NOT NULL,
    commit_sha text NOT NULL,
    base text NOT NULL,
    state text NOT NULL DEFAULT 'watched',
    checks jsonb NOT NULL DEFAULT '[]',
    goal_id text NOT NULL DEFAULT '',
    task_id text NOT NULL DEFAULT '',
    rerun_at timestamptz,
    looked_at timestamptz,
    PRIMARY KEY (repo, commit_sha)
);

CREATE INDEX base_repair_looked ON base_repair (repo, looked_at DESC);
