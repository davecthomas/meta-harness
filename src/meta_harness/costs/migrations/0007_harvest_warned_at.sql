-- When a source's failed harvest was last warned of. The same error is not warned of again until its time is up
-- (costs/store.py, failed). It is kept here, not in the planner's memory, so a deploy's restart keeps the pace.
-- Null until a failure is warned of.
ALTER TABLE harvest ADD COLUMN warned_at timestamptz;
