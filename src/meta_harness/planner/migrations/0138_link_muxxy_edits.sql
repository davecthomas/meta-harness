-- What Muxxy itself did to the issue, so that nobody reads it as a person's change. muxxy_words: the hash of the
-- issue's title and body as Muxxy's last edit left them (planner/own_edits.py). moved_to: the tracker status Muxxy last
-- moved it to, by the tracker's own name for it. moving_to: the status, by Muxxy's own name for it, of a move it asked
-- the tracker for and has no answer to yet, null when none is under way.
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS muxxy_words text;
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS moved_to text;
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS moving_to text;
