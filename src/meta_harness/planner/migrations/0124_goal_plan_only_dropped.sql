-- A goal's stop is its stops_after column alone (docs/technical-design.md, "Goal types"). Migration 0123 kept
-- plan_only in step with it for the code from before that read plan_only. No release since 1.93.2 reads or writes
-- plan_only, and a later one runs beside this migration while the deploy restarts the services. The trigger goes
-- first, then its function, then the column, so no write fires a trigger whose column is gone.
DROP TRIGGER IF EXISTS goal_plan_only_follows_stop ON planner.goal;
DROP FUNCTION IF EXISTS planner.goal_plan_only_follows_stop();
ALTER TABLE planner.goal DROP COLUMN IF EXISTS plan_only;
