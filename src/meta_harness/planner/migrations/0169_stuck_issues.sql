-- When the planner first found that nothing moves an open issue (still_since), when that had lasted long enough to call
-- the issue stuck and log it (stuck_at), and when Muxxy planned the issue again itself for that (stuck_step_at).
-- Empty for an issue that something moves (planner/stuck.py). Kept on the link, so a restart loses no wait and two
-- planners agree.
ALTER TABLE planner.issue_link
    ADD COLUMN IF NOT EXISTS still_since timestamptz,
    ADD COLUMN IF NOT EXISTS stuck_at timestamptz,
    ADD COLUMN IF NOT EXISTS stuck_step_at timestamptz;
-- The kind of hold the issue's tracker was last told of (planner/tracker_replies.py), beside the reason it was given
-- (replied): a hold is told once, whatever its reason counts or times. Empty for one told before this column.
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS replied_hold text;
