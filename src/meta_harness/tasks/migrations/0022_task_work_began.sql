-- When the task's current work began: the last send-back that started it afresh from the base (a reopen, a renew,
-- a start over, or a retry that does not go on). A retry after a failure that was not the work's goes on only from
-- a run that ended after it (run_service resume_state). Null for a task never so sent back: all its runs count.
ALTER TABLE tasks.task ADD COLUMN IF NOT EXISTS work_began_at timestamptz;
