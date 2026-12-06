-- When the goal's owner deleted it (goal_cleanup.py): the goal leaves every list a person sees, and its spend
-- stays counted. Null for a goal not deleted. Undo clears it.
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS deleted_at timestamptz;
