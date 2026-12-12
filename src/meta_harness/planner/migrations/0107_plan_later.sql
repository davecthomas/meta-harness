-- The work a plan leaves for later, one line each (planner/later_work.py): a plan writes a few tasks, and the
-- planner plans these lines once those tasks have ended. Null and empty both mean the plan names none.
ALTER TABLE planner.plan ADD COLUMN IF NOT EXISTS later jsonb;
