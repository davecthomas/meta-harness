-- Created by Muxxy in run t-54e8bcd6b1aa:run-2 on harness:pi-careful/claude:claude-opus-5-5.

-- A hash of an issue's title and body (copies.text_hash), kept while a watching goal holds the issue because its
-- plan had a problem the planner could not fix (planner/plan_holds.py). The sweep plans the issue again once its
-- text no longer has this hash. Empty for every other issue, and until the first sweep after the hold reads it.
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS held_text_hash text;
