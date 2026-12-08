-- Created by the meta-harness in run t-ff5d1f7f8eac:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- How many merged pull requests in a row lacked a rule Muxxy asked a task to add (planner/lessons.py). The rule
-- is removed at the second.
ALTER TABLE planner.repo_rule ADD COLUMN IF NOT EXISTS misses integer NOT NULL DEFAULT 0;
