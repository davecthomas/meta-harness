-- Created by the meta-harness in run t-23d14974fd3b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- What the money did, as the AI models page names its jobs (costs/activity.py). A row from before this column has
-- none, and the Performance page counts it as Other. The key gains the column so two activities of one task on one
-- day stay two rows.
ALTER TABLE daily_cost ADD COLUMN activity text NOT NULL DEFAULT '';
ALTER TABLE daily_cost DROP CONSTRAINT daily_cost_pkey;
ALTER TABLE daily_cost ADD PRIMARY KEY (day, source, item, goal_id, task_id, repo, model, engine, operator, activity);

ALTER TABLE hourly_cost ADD COLUMN activity text NOT NULL DEFAULT '';
ALTER TABLE hourly_cost DROP CONSTRAINT hourly_cost_pkey;
ALTER TABLE hourly_cost ADD PRIMARY KEY (hour, source, item, goal_id, task_id, repo, model, engine, operator, activity);
