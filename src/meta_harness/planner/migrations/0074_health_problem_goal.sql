-- System health's Fix it (VL-15206, docs/specs/system-health.md): the sysadmin goal working a problem's issue,
-- when it started, and who started it (a sysadmin's name, or auto_start). Set as the problem moves to fixing.
ALTER TABLE health_problem ADD COLUMN goal_id text;
ALTER TABLE health_problem ADD COLUMN goal_started_at timestamptz;
ALTER TABLE health_problem ADD COLUMN goal_started_by text;
