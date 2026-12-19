-- When the document was first read after its fix merged (planner/document_improve.py was_read). Only that read
-- settles what the fix applied: a later read at another version is a later edit, which the next review reads. Empty
-- for a fix that has not landed, or whose document nobody has read since it merged.
ALTER TABLE planner.document_fix ADD COLUMN IF NOT EXISTS read_at timestamptz;
-- A fix that landed before this column, and that keeps no reason its document could not be read, had its document
-- read when it merged.
UPDATE planner.document_fix SET read_at = coalesce(landed_at, updated_at)
WHERE state = 'landed' AND coalesce(why, '') = '' AND read_at IS NULL;
