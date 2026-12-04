-- System health's automatic start (VL-15206, docs/specs/system-health.md, Automatic start).
-- first_dismissed_at: when the problem was first dismissed. A dismissal's own columns are cleared when it ends, and
-- a problem dismissed once never starts a goal on its own. No event records a dismissal, so the backfill knows only
-- the dismissals still in force: one that ended before this migration is not known.
ALTER TABLE health_problem ADD COLUMN first_dismissed_at timestamptz;
UPDATE health_problem SET first_dismissed_at = dismissed_at WHERE dismissed_at IS NOT NULL;
-- auto_held: why the last automatic start pass did not start a goal on this filed high defect, naming the limit
-- that held it and what to do. Null when no pass held it.
ALTER TABLE health_problem ADD COLUMN auto_held text;
-- auto_failed_at: when a goal System health started on its own ended with no merged fix. Such a problem never
-- starts on its own again: it waits for a sysadmin.
ALTER TABLE health_problem ADD COLUMN auto_failed_at timestamptz;
-- Each goal System health started on its own, kept so the starts of the last 24 hours are counted even after the
-- problem moved on or was forgotten.
CREATE TABLE health_auto_start (
    goal_id text PRIMARY KEY,
    signature text NOT NULL,
    started_at timestamptz NOT NULL
);
CREATE INDEX health_auto_start_at ON health_auto_start (started_at);
-- What System health's own model calls cost, outside any goal: each issue draft, paid when it is made whether or not
-- it is filed, a fixed margin for a draft that failed (the gateway gives no cost for it), and the writing pass over
-- the drafted title and body. The month's sum counts against monthly_budget.
CREATE TABLE health_spend (
    id bigserial PRIMARY KEY,
    at timestamptz NOT NULL,
    signature text NOT NULL,
    what text NOT NULL,
    usd numeric(14, 6) NOT NULL
);
CREATE INDEX health_spend_at ON health_spend (at);
