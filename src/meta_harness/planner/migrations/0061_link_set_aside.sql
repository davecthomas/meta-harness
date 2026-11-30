-- Why a goal that asks nobody goes on without the issue (planner/aside.py). NULL for one it works on. It stays
-- when the goal ends, for the goal's report.
ALTER TABLE planner.issue_link ADD COLUMN set_aside text;
