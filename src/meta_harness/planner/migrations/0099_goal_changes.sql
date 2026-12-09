-- Created by the meta-harness in run t-4b63ab993d53:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- Created by the meta-harness in run t-8a5a26e3c599:run-1.

-- The changes people asked for on a goal, oldest first: a list of {"text", "by", "at", "plan_version"}.
-- plan_version is null until a plan takes the change in.
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS changes jsonb;
