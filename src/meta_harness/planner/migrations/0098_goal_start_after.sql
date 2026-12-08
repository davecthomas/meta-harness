-- Created by the meta-harness in run t-b5a258203489:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- The goals a new goal waits for, and the picked issues an awaited goal holds for it.
-- start_after_refs is a list of {"ref", "repo"}, claimed once the awaited goal ends.
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS start_after text[];
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS start_after_refs jsonb;
