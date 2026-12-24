-- What a run started from and what it was allowed, which a task's stop keeps (tasks.stop). started_at: when its model
-- key was granted. base_sha: the commit its clone started at. limits: its turns, minutes, dollars and disk. All are
-- null for a run from before them, and for one that never started.
ALTER TABLE run_service.run ADD COLUMN IF NOT EXISTS started_at timestamptz;
ALTER TABLE run_service.run ADD COLUMN IF NOT EXISTS base_sha text;
ALTER TABLE run_service.run ADD COLUMN IF NOT EXISTS limits jsonb;
-- The same two for a run that is still going, or that a cancel ended before it answered: its row in run is written
-- only once it has ended, and takes them from here.
ALTER TABLE run_service.run_cost ADD COLUMN IF NOT EXISTS base_sha text;
ALTER TABLE run_service.run_cost ADD COLUMN IF NOT EXISTS limits jsonb;
