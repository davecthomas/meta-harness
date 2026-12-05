-- System health's summaries (VL-15232, docs/specs/system-health.md, Summaries): a few plain sentences on a defect or
-- outage that needs a sysadmin, written by the health_issue job, shown on its Health page card and in its issue.
-- summary: the text, through the writing pass. summary_at: when it was written. summary_basis: what it was written
-- from (kind, priority, times it came back after a fix, the newest message's template), which says when it is
-- written again. summary_failed_at: when the last try failed; it is not tried again for a day.
ALTER TABLE health_problem ADD COLUMN summary text;
ALTER TABLE health_problem ADD COLUMN summary_at timestamptz;
ALTER TABLE health_problem ADD COLUMN summary_basis jsonb;
ALTER TABLE health_problem ADD COLUMN summary_failed_at timestamptz;
-- summary_told: the summary its issue was last given, in its body or a comment, so a new one is told once.
ALTER TABLE health_problem ADD COLUMN summary_told text;
