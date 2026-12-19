-- What a task is for beside its type (tasks/kinds.py): plan_review, document_review, document_fix, or '' for an
-- ordinary task, set once when it is made. Null on a task made before kinds were kept, which each reader knows by
-- the test it used before.
ALTER TABLE tasks.task ADD COLUMN IF NOT EXISTS kind text;
-- For the fix of a document that becomes a new file: the text the pull request's first commit adds at the task's one
-- path, as Muxxy read the document (run_service/document_fix.py). Null for every other task.
ALTER TABLE tasks.task ADD COLUMN IF NOT EXISTS seed text;
