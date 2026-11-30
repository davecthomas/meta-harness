-- Why Muxxy could not repair a failing base by itself, once it could not: its fix task could not be started, or
-- ended with the same checks still failing. While it is set, the goal's operator is asked. Empty until then.
ALTER TABLE planner.base_fix ADD COLUMN why text NOT NULL DEFAULT '';
