-- The outside system a task waits on (meta_harness/outside.py), for a task whose owner is `outside`. Null for
-- every other task, and for a row written before.

ALTER TABLE standing ADD COLUMN system text;
