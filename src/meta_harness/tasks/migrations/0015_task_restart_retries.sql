-- Created by the meta-harness in run t-06be420d917b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- How many times the supervisor retried a task that failed because the worker restarted. These retries are not
-- drives. The count caps them: past it the task waits for an operator. It is set back to 0 wherever drives is.

ALTER TABLE task ADD COLUMN restart_retries integer NOT NULL DEFAULT 0;
