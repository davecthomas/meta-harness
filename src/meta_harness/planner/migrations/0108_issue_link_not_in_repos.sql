-- The repos a plan found the issue's code is not in (planner/issue_repo.py): the goal's repos when a plan left
-- the issue out as work in another repo. The issue is then held for its repo, and goes on only in a repo that
-- is not listed here. Null: no plan found that.
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS not_in_repos text[];
