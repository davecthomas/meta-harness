-- Whether a problem is a defect only because many tasks or goals shared a task's own failure (health/rules.py
-- `shared`): read by a sysadmin as a pattern, never filed or fixed. Null until a sweep works it out.
ALTER TABLE planner.health_problem ADD COLUMN IF NOT EXISTS shared_work boolean;
