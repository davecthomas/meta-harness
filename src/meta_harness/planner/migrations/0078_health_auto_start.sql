-- System health's automatic start (VL-15206, docs/specs/system-health.md, Automatic start).
-- first_dismissed_at: when the problem was first dismissed. A dismissal's own columns are cleared when it ends, and
-- a problem dismissed once never starts a goal on its own.
ALTER TABLE health_problem ADD COLUMN first_dismissed_at timestamptz;
UPDATE health_problem SET first_dismissed_at = dismissed_at WHERE dismissed_at IS NOT NULL;
-- auto_held: why the last automatic start pass did not start a goal on this filed high defect, naming the limit
-- that held it and what to do. Null when no pass held it.
ALTER TABLE health_problem ADD COLUMN auto_held text;
-- Each goal System health started on its own, kept so the starts of the last 24 hours are counted even after the
-- problem moved on or was forgotten.
CREATE TABLE health_auto_start (
    goal_id text PRIMARY KEY,
    signature text NOT NULL,
    started_at timestamptz NOT NULL
);
CREATE INDEX health_auto_start_at ON health_auto_start (started_at);
