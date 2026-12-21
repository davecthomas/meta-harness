-- The GitHub account's own number, beside its login: the address GitHub credits a co-author at names both
-- (meta_harness/logins.py). Null for a connection made before it was kept, until the next read of its repos.
ALTER TABLE planner.github_connection ADD COLUMN IF NOT EXISTS user_id BIGINT;
