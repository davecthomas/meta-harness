-- status_changed_at does not move when a task stays in the same status with a different cause.
ALTER TABLE tasks.task ADD COLUMN IF NOT EXISTS status_revision bigint NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS tasks.health_impact (
    task_id text NOT NULL REFERENCES tasks.task (id) ON DELETE CASCADE,
    attempt integer NOT NULL,
    -- An older producer can name the cause without knowing the operation that failed.
    failure_id text,
    scoped_key text,
    cause text NOT NULL,
    blocked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    stop_id bigint REFERENCES tasks.stop (id) ON DELETE SET NULL,
    revision bigint NOT NULL,
    released_at timestamptz,
    CHECK ((failure_id IS NULL) = (scoped_key IS NULL)),
    UNIQUE (task_id, failure_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_current_impact ON tasks.health_impact (task_id) WHERE released_at IS NULL;

-- The trigger runs as the old service as soon as this transaction commits. Give it only
-- the columns it uses, with rows closed until row_rules installs the task policies.
-- A fresh install has no application role yet and no old service running.
ALTER TABLE tasks.health_impact ENABLE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF to_regrole('muxxy_app') IS NOT NULL THEN
        GRANT SELECT (task_id, released_at), UPDATE (released_at, revision) ON tasks.health_impact TO muxxy_app;
    END IF;
END
$$;

-- A writer from before this migration knows neither revision nor link. Fence its status writes too,
-- including a change of reason alone. The task itself still says whether work is blocked.
CREATE OR REPLACE FUNCTION tasks.advance_status_revision() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    NEW.status_revision := OLD.status_revision + 1;
    UPDATE tasks.health_impact SET released_at = clock_timestamp(), revision = NEW.status_revision
        WHERE task_id = OLD.id AND released_at IS NULL;
    RETURN NEW;
END
$$;
CREATE OR REPLACE TRIGGER advance_status_revision
    BEFORE UPDATE OF status, cancel_requested ON tasks.task
    FOR EACH ROW WHEN (NEW.status_revision = OLD.status_revision)
    EXECUTE FUNCTION tasks.advance_status_revision();
