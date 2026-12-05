-- System health's summaries (VL-15232, docs/specs/system-health.md, Summaries): a few plain sentences on a defect or
-- outage that needs Muxxy, written by the health_issue job, shown on its Health page card and in its issue.
-- summary: the text, through the writing pass. summary_at: when it was written. summary_basis: what it was written
-- from (kind, priority, times it came back after a fix, the newest message's template), which says when it is
-- written again. summary_failed_at: when the last try failed; it is not tried again for a day.
ALTER TABLE health_problem ADD COLUMN summary text;
ALTER TABLE health_problem ADD COLUMN summary_at timestamptz;
ALTER TABLE health_problem ADD COLUMN summary_basis jsonb;
ALTER TABLE health_problem ADD COLUMN summary_failed_at timestamptz;
-- summary_told: the summary its issue was last given, in its body or a comment, and when. An issue filed before
-- summaries is marked with a sentinel: its summary rides on the next comment due, and is never posted by itself.
ALTER TABLE health_problem ADD COLUMN summary_told text;
ALTER TABLE health_problem ADD COLUMN summary_told_at timestamptz;
UPDATE health_problem SET summary_told = '(filed before summaries)' WHERE issue_ref IS NOT NULL;
-- comment_failed_at: when the tracker last refused a comment on its issue; none is tried again for a day.
ALTER TABLE health_problem ADD COLUMN comment_failed_at timestamptz;
-- summary_held: why the last sweep wrote no summary that was due (no model, the budget, late costs, the day's
-- cap), which the Health page shows; null when none was held.
ALTER TABLE health_cursor ADD COLUMN summary_held text;
ALTER TABLE health_cursor ADD COLUMN summary_held_config text;
