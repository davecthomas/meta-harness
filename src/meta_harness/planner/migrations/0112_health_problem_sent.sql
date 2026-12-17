-- When a sysadmin last pressed "Send to the self-healing goal" on the problem (health/store.py, send). It lifts each
-- hold on the problem that began before it (store.auto_hold), so its issue gets System health's label and the goal
-- that watches the label fixes it. A hold that begins after it holds again. Null until a sysadmin sends it.
ALTER TABLE planner.health_problem ADD COLUMN IF NOT EXISTS sent_at timestamptz;
