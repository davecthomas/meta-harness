-- The repos a task's runs read besides their own: each is cloned read-only at /repos/<owner>/<name>, and
-- nothing in one is published (docs/technical-design.md, "Picking repos").
ALTER TABLE tasks.task ADD COLUMN IF NOT EXISTS reads text[] NOT NULL DEFAULT '{}';
