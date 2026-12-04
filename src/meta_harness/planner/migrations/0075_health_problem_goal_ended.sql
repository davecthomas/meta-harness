-- System health's Fix it (VL-15206): the last sysadmin goal that ended without fixing a problem, its status and
-- when it ended, kept on the row once the problem goes back to filed, so the Health page says what happened.
ALTER TABLE health_problem ADD COLUMN goal_ended_id text;
ALTER TABLE health_problem ADD COLUMN goal_ended_status text;
ALTER TABLE health_problem ADD COLUMN goal_ended_at timestamptz;
