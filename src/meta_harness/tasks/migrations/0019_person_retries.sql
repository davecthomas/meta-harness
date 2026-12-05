-- How often a person retried the task, or it was made again from its issue. Unlike retries, the Task Manager's
-- drives and recoveries leave it as it is: a failed check is re-run once for each (run_service activities).
ALTER TABLE tasks.task ADD COLUMN IF NOT EXISTS person_retries integer NOT NULL DEFAULT 0;
