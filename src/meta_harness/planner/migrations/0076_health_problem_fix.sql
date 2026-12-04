-- System health's verification (VL-15206, docs/specs/system-health.md): the fix a sysadmin goal merged, the deploy
-- that holds it and when 24 quiet hours after it verified the fix, or when the problem came back after it.
-- fix_sha, fix_pr_url, fix_task_id, fix_repo, fix_merged_at: the merge, set as the problem moves to fix merged.
ALTER TABLE health_problem ADD COLUMN fix_sha text;
ALTER TABLE health_problem ADD COLUMN fix_pr_url text;
ALTER TABLE health_problem ADD COLUMN fix_task_id text;
ALTER TABLE health_problem ADD COLUMN fix_repo text;
ALTER TABLE health_problem ADD COLUMN fix_merged_at timestamptz;
-- deploy_check: the check that says the merge is live; deploy_note: what the wait or the deploy time rests on.
ALTER TABLE health_problem ADD COLUMN deploy_check text;
ALTER TABLE health_problem ADD COLUMN deployed_at timestamptz;
ALTER TABLE health_problem ADD COLUMN deploy_note text;
ALTER TABLE health_problem ADD COLUMN verified_at timestamptz;
-- regressed_count: how many times it came back after a deployed fix, which keeps it from starting on its own.
-- regressed_at and regressed_seen: when it last came back, and how many times it was logged after that deploy.
ALTER TABLE health_problem ADD COLUMN regressed_count integer NOT NULL DEFAULT 0;
ALTER TABLE health_problem ADD COLUMN regressed_at timestamptz;
ALTER TABLE health_problem ADD COLUMN regressed_seen integer;
