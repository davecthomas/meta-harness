-- The GitHub account's own number, beside its login: the address GitHub credits a co-author at names both
-- (meta_harness/logins.py). Null for a connection made before it was kept, until the next read of its repos.
ALTER TABLE planner.github_connection ADD COLUMN IF NOT EXISTS user_id BIGINT;

-- The repo an issue's work is in, while its goal holds the issue because it cannot add that repo beside the ones it
-- has (muxxy_devs.why_not_together). The issue's card names it. Null for every other issue.
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS held_repo TEXT;
