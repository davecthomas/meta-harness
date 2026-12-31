-- A recent reader clock alone does not prove continuity for every service.
ALTER TABLE planner.health_generation ADD COLUMN trial_sources jsonb;

-- Receipts can expire before the interval that lists them, or the other way around.
-- Preserve the match, not the raw evidence, until both sides have aged out.
ALTER TABLE planner.health_report_interval ADD COLUMN confirmed uuid[] NOT NULL DEFAULT '{}';
ALTER TABLE planner.health_report ADD COLUMN listed boolean NOT NULL DEFAULT false;
