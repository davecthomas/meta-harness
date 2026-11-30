-- What a YOLO goal left out of its plan, when the planner could not settle a problem in it (planner/sound.py):
-- a new task by its draft id, or an issue by its ref. For the goal's report.
CREATE TABLE planner.plan_left_out (
    goal_id text NOT NULL REFERENCES planner.goal (id) ON DELETE CASCADE,
    name text NOT NULL,
    title text NOT NULL,
    why text NOT NULL,
    left_out_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (goal_id, name)
);
