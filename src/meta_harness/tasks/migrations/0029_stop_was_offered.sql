-- Whether the table of failures (stop_steps/table.py) offered the step that started the task again after this stop.
-- Nothing acts on it: `mh stop-steps` reads how the run after it ended, before the table decides any step. Null for a
-- start from before this column, and for one where what the table offers could not be worked out.
ALTER TABLE tasks.stop ADD COLUMN IF NOT EXISTS was_offered boolean;
