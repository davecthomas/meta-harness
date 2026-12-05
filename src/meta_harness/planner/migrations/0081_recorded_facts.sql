-- The outside system an issue's hold waits on (outside.py IDS), as a fact beside its kind. A link held before
-- this column has none, and is read by its reason's words (supervisor/failures.py from_words).
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS held_system text;
-- The kind and facts of each reason a plan cannot be approved for that its own validation does not make
-- (planner/plans.py OTHER): a planning run that stopped or ended, and a task sized too large or lacking parts.
ALTER TABLE planner.plan ADD COLUMN IF NOT EXISTS invalid_facts jsonb;
