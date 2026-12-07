-- The deploys System health knows of (health/deploys.py): a problem seen only while one restarted the services is
-- the deploy's. One row for each deploy_window event that started one, keyed by its position; its end, once sent.
CREATE TABLE IF NOT EXISTS health_deploy (
    position bigint PRIMARY KEY,
    commit text NOT NULL,
    started_at timestamptz NOT NULL,
    ended_at timestamptz,
    outcome text
);
-- The last deploy_window event read, beside the last service_problem event read.
ALTER TABLE health_cursor ADD COLUMN IF NOT EXISTS deploy_position bigint NOT NULL DEFAULT 0;
