-- When an epic or issue whose document a fix adds as a file got its comment that links the fix's pull request
-- (planner/document_improve.py). Kept apart from told_at, the pull request's own comment, so a comment that fails
-- is tried again alone and the other is never posted twice.
ALTER TABLE planner.document_fix ADD COLUMN IF NOT EXISTS linked_at timestamptz;
