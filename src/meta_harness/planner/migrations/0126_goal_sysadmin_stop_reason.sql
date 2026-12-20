-- The reason a sysadmin gave when they stopped another user's goal (planner/goal_moves.py stop), kept while the goal
-- stays paused: the line at the top of the goal's page says it. Any move of the goal's status clears it, such as its
-- owner's resume (store.update). Empty for every other goal.
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS sysadmin_stop_reason text;
