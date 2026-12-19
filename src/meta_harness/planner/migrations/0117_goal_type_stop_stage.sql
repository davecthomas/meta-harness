-- What kind of goal it is, by its name in planner/goal_types.py: issues, spec, describe, watch or self_healing. Null
-- for a goal saved before this column or by code from before it: goal_types.of works it out from the goal's fields.
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS goal_type text;
-- The stage the goal stops after, plan or build. Null for a goal from before: plan_only says plan, else its type's
-- last stage. plan_only is written beside it (goal_types.stop_fields), so code from before still stops the goal.
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS stops_after text;
-- The stage the goal is in. Null: goal_types.stage works it out from the goal's status, its plan's approval and
-- its stop.
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS stage text;

-- Where the goal's specification lives: file (a file in one of the goal's repos), issue (an issue of its tracker,
-- whose description it is) or upload. Null for one saved before this column, which counts as an upload (specs.py).
ALTER TABLE planner.goal_spec ADD COLUMN IF NOT EXISTS source text;
-- For a file: the repo that holds it, as the registry spells it, and its path there.
ALTER TABLE planner.goal_spec ADD COLUMN IF NOT EXISTS repo text;
ALTER TABLE planner.goal_spec ADD COLUMN IF NOT EXISTS path text;
-- For an issue: its ref, as jira:PROJ-12.
ALTER TABLE planner.goal_spec ADD COLUMN IF NOT EXISTS ref text;
