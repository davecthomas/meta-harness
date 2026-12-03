-- What held an issue, as a fact beside the reason written for people (supervisor/failures.py HOLDS). Read where
-- the reason's words were read. A link held before this column has none, and is read by its words.
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS held_kind text;
