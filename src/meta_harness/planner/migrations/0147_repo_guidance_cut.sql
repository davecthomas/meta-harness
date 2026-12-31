-- Created by Muxxy in run t-82c28206e538:run-1 on harness:pi-lean/claude:claude-opus-5-5.

-- The rules the last check of a repo's AGENTS.md could not judge, since the model's answer was cut at its length
-- limit, and when (planner/lessons.py, _check_repo). They wait a day, or until the file's blob changes, before the
-- model is asked about them again. Both are nullable, so code from before this change runs beside it.
ALTER TABLE planner.repo_guidance ADD COLUMN IF NOT EXISTS cut_rules bigint[];
ALTER TABLE planner.repo_guidance ADD COLUMN IF NOT EXISTS cut_at timestamptz;
