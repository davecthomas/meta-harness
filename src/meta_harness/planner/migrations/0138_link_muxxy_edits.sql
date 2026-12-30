-- What Muxxy itself did to the issue, so that nobody reads it as a person's change. muxxy_words: the hash of the
-- issue's title and body as Muxxy's last edit left them (planner/own_edits.py). moved_to: the tracker status Muxxy last
-- moved it to, by the tracker's own name for it.
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS muxxy_words text;
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS moved_to text;
