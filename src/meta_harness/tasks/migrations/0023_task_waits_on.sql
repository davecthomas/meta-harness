-- Created by the meta-harness in run t-c74b0c748e22:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- The issues a blocked task still waits for, kept current by the planner's sweep as they close. Null until a
-- sweep finds one closed: every issue in depends_on is then still open. depends_on keeps every issue it waited for.
ALTER TABLE tasks.task ADD COLUMN IF NOT EXISTS waits_on text[];
