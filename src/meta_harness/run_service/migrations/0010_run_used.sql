-- What a run started from, what it was allowed and when it worked, which a task's stop keeps (tasks.stop). started_at:
-- when its grant was given and its agent started. stopped_at: when the agent stopped. ended_at stays when the run was
-- recorded, which for one of several parallel attempts is once the last of them has ended. base_sha: the commit its
-- clone started at. limits: its turns, minutes, dollars and disk. ended_on: for a run with no end_reason, the type of
-- the error that ended it. All are null for a run from before them, and for one that never started.
ALTER TABLE run_service.run ADD COLUMN IF NOT EXISTS started_at timestamptz;
ALTER TABLE run_service.run ADD COLUMN IF NOT EXISTS stopped_at timestamptz;
ALTER TABLE run_service.run ADD COLUMN IF NOT EXISTS base_sha text;
ALTER TABLE run_service.run ADD COLUMN IF NOT EXISTS limits jsonb;
ALTER TABLE run_service.run ADD COLUMN IF NOT EXISTS ended_on text;
-- A run with no result, which an error or its task's cancel ended, has the turns it finished, counted from its events.
-- One it had only started is not among them: a run stopped in its first turn, as in an outage, did no work.
COMMENT ON COLUMN run_service.run.turns IS
    'The turns the run took. For a run with no result, the turns it finished, or null when they could not be counted.';
-- The same for a run that is still going, or that ended before anything recorded it: its row in run is written only
-- after it has ended, and takes them from here. turns: as its result says them, kept in case the result is lost.
ALTER TABLE run_service.run_cost ADD COLUMN IF NOT EXISTS started_at timestamptz;
ALTER TABLE run_service.run_cost ADD COLUMN IF NOT EXISTS stopped_at timestamptz;
ALTER TABLE run_service.run_cost ADD COLUMN IF NOT EXISTS base_sha text;
ALTER TABLE run_service.run_cost ADD COLUMN IF NOT EXISTS limits jsonb;
ALTER TABLE run_service.run_cost ADD COLUMN IF NOT EXISTS turns integer;
