-- The parts of an undone split that were done before it was undone, each {ref, title} (planner/undo_split.py):
-- its task's brief names them so it does not do them again. Not null marks an issue whose split a person took
-- back, which Muxxy does not split again by itself. Null for every other issue.
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS split_undone jsonb;
