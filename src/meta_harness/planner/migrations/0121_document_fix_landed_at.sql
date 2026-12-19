-- When a document's fix merged (planner/document_improve.py). A document that cannot be read after the merge is read
-- again at each pass for a while counted from this time, so a write to the fix since, such as why the read failed,
-- never moves it. Empty for a fix that has not landed, or that landed before this column.
ALTER TABLE planner.document_fix ADD COLUMN IF NOT EXISTS landed_at timestamptz;
