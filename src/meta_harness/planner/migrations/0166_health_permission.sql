-- The scoped key already identifies the service, log call and permissions with their levels.
-- Keep the installation owner after the log message ages out, never a cached check result.
CREATE TABLE planner.health_permission (
    scoped_key text PRIMARY KEY,
    owner text,
    last_seen timestamptz NOT NULL
);
