-- The decision's kind and facts (said.py KINDS), so the Task API serves the sentence a person reads for a
-- task's standing, as the task_standing event does. Null for a row written before: its reason is cleaned.

ALTER TABLE standing ADD COLUMN kind text;
ALTER TABLE standing ADD COLUMN facts jsonb;
