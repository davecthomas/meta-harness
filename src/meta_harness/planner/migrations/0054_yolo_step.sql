-- Each step a YOLO goal's plan took without asking (planner/yolo.py): one row for an action on a version of
-- the plan, so a step is taken once however often the planner's loop passes, and its tries can be counted.
CREATE TABLE IF NOT EXISTS planner.yolo_step (
    goal_id text NOT NULL,
    action text NOT NULL,
    plan_version integer NOT NULL,
    taken_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (goal_id, action, plan_version)
);
