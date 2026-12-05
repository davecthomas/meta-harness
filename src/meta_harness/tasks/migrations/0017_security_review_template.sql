-- A security verdict belongs to the prompt that gave it, so a change an earlier prompt judged is read once more
-- under a new one (run_service/security_review.py). Rows from before this have no template.
ALTER TABLE security_review ADD COLUMN template text;

-- How many fix runs the task has had for a change a security review refused, since a person last retried,
-- started over or merged it. Past security_review.FIX_RUNS the change is a person's to decide.
ALTER TABLE task ADD COLUMN security_fixes integer NOT NULL DEFAULT 0;
