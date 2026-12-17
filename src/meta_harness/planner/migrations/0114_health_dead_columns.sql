-- What no running code reads now, dropped. The issue draft and its failure time were replaced by the check of a
-- problem's code (0113, health/assess.py). The automatic start's table, why it held a problem and who started a
-- problem's goal went when System health stopped starting goals of its own (0112).
ALTER TABLE planner.health_problem DROP COLUMN IF EXISTS draft;
ALTER TABLE planner.health_problem DROP COLUMN IF EXISTS draft_failed_at;
ALTER TABLE planner.health_problem DROP COLUMN IF EXISTS auto_held;
ALTER TABLE planner.health_problem DROP COLUMN IF EXISTS goal_started_by;
DROP TABLE IF EXISTS planner.health_auto_start;
