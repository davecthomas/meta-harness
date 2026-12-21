-- Created by Muxxy in run t-dc9aa4ac7cf0:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- Set once the sweep has lifted an issue's plan-problem hold by itself because the problem was a wait on a name
-- no plan has (planner/plan_holds.py, `unknown_wait`). A second hold for that problem stays until the issue's text
-- changes or its owner presses Plan again, which clear it. False for every issue until then.
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS hold_auto_lifted boolean NOT NULL DEFAULT false;
