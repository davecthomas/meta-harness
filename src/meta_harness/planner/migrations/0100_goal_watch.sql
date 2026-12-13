-- Created by the meta-harness in run t-3f17a3fdb474:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- Created by the meta-harness in run t-ea11e28a2d3d:run-1.

-- The label watch (docs/technical-design.md, "Watch columns"). All three columns are nullable, so old code runs beside them.
-- watch: {"repos": [], "since": "<time>", "stopped_at": null}. intake_at: when the goal's open intake started.
-- repo_reason: why the planner chose the issue's repo.
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS watch jsonb;
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS intake_at timestamptz;
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS repo_reason text;
