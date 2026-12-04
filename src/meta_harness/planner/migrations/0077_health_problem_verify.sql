-- System health's verification, second part (VL-15206, docs/specs/system-health.md).
-- fix_tries and fix_error: how many times in a row the tracker or the code host refused a fix's next step for good,
-- and what it said; past a bound the step goes on without them and the row says so.
ALTER TABLE health_problem ADD COLUMN fix_tries integer NOT NULL DEFAULT 0;
ALTER TABLE health_problem ADD COLUMN fix_error text;
-- verified_commented: the issue was told the fix is verified, so a retry of the close never says it twice.
ALTER TABLE health_problem ADD COLUMN verified_commented boolean NOT NULL DEFAULT false;
-- deploy_assumed: no deploy could be seen, so the merge time stands for it; a return then is not counted as a
-- regression in regressed_count.
ALTER TABLE health_problem ADD COLUMN deploy_assumed boolean NOT NULL DEFAULT false;
-- fix_stale_at: the fix's deploy never passed within a week of its merge, so the problem was filed again.
ALTER TABLE health_problem ADD COLUMN fix_stale_at timestamptz;
-- read_through: the time up to which service_problem events have been read into sightings, so a fix is verified
-- only once its quiet day has been read.
ALTER TABLE health_cursor ADD COLUMN read_through timestamptz;
