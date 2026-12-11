-- A deploy repeats no work (docs/technical-design.md, "First principles").
--
-- When each pass that runs by the clock last started (passes.due), so a restart runs none before its time. They
-- were kept in the planner's memory, and every deploy ran the daily read of security alerts again.
CREATE TABLE IF NOT EXISTS planner.pass_due (
    name text PRIMARY KEY,
    started_at timestamptz NOT NULL
);

-- What one change fixes, for each security alert filed: its advisory (a CVE or GHSA id), its package, or its rule
-- in its file (planner/security_alerts.py). A new alert that shares one with an open issue goes on that issue.
ALTER TABLE planner.security_alert ADD COLUMN IF NOT EXISTS fixes text[] NOT NULL DEFAULT '{}';
