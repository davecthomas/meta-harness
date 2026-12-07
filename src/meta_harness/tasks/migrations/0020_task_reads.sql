-- The repos a task's runs read besides their own: each is cloned read-only at /repos/<owner>/<name>, and
-- nothing in one is published (docs/specs/repos-across-an-account.md).
ALTER TABLE tasks.task ADD COLUMN IF NOT EXISTS reads text[] NOT NULL DEFAULT '{}';
