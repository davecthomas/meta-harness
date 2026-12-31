-- Keep the original request's lookup data, not its text or permission to send again.
ALTER TABLE planner.health_tracker_step ADD COLUMN lookup jsonb;
ALTER TABLE planner.health_tracker_step ADD COLUMN checked_at timestamptz;
ALTER TABLE planner.health_tracker_step ADD COLUMN warned_at timestamptz;
CREATE INDEX health_tracker_pending ON planner.health_tracker_step (checked_at NULLS FIRST, started_at)
    WHERE state = 'pending';
