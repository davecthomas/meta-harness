-- Created by Muxxy in run t-dc9aa4ac7cf0:run-4 on harness:pi-lean/claude:claude-sonnet-5-5.

-- Created by Muxxy in run t-dc9aa4ac7cf0:run-2 on harness:pi-lean/claude:claude-sonnet-5-5.

-- The kind of problem a plan-problem hold is for (planner/plans.py `cause_of`), recorded when the issue is held.
-- Holds made before this column keep only their reason, so the two wordings of an unknown wait are read once here.
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS held_cause text;
UPDATE planner.issue_link SET held_cause = 'unknown_wait'
WHERE held_kind = 'plan_problem' AND held_cause IS NULL
  AND (held_reason LIKE '%isn''t in the plan%' OR held_reason LIKE '%is not in the plan%');
