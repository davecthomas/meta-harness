-- What the issue builder paid for to make an issue ready before it filed it (planner/issue_builder.py), kept on
-- its filing so a retry pays for nothing twice and the sweep does not size the issue again.
-- The parts the builder drafted for the issue, by name (acceptance_checks, paths, testable_outcome), each as the
-- text of its section. Null until one is drafted.
ALTER TABLE planner.filing ADD COLUMN IF NOT EXISTS drafted jsonb;
-- The issue's sizing as the builder made or carried it, with the hash of the words it sized, the hash of the words
-- it wrote and the parts it added after the sizing. Null until sized.
ALTER TABLE planner.filing ADD COLUMN IF NOT EXISTS sizing jsonb;
-- The last try to draft what the issue lacked that failed: why, how many tries failed in a row, the hash of the
-- draft it was for and when the next try is due. Null once a try drafts them.
ALTER TABLE planner.filing ADD COLUMN IF NOT EXISTS not_completed jsonb;
-- The sweep finds an issue's filing by its ref.
CREATE INDEX IF NOT EXISTS filing_ref ON planner.filing (ref);
