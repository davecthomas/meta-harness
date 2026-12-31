-- The old scheduler sends no Health claim. Remember the exact attempt while
-- Temporal may have accepted it but the worker has not left the queue yet.
ALTER TABLE tasks.task ADD COLUMN legacy_start_attempt integer;
