-- Created by the meta-harness in run t-09b2d0e9d3e0:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- Who wrote a task's status reason: 'person' for a reason a person gave, null for Muxxy's own.
ALTER TABLE tasks.task ADD COLUMN IF NOT EXISTS reason_author text;
