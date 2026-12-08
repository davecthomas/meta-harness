-- Created by the meta-harness in run t-c03e70d3f91e:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- Why Muxxy picked each of a goal's repos: a JSON object from the repo's name to its reason. NULL: none picked.
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS repo_reasons jsonb;
