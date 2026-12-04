-- System health's filing (VL-15203, docs/specs/system-health.md): the issue a problem is filed as, and what the
-- issue was last told. issue_ref is the tracker's ref, issue_url where a person reads it. noted holds the
-- priority and counts the issue last carried, at noted_at, so a comment is posted only when they changed by half
-- or more, at most once a day. filing_tried_at is when an automatic filing last failed, so a failing tracker is
-- not asked, and the model not paid, at every sweep. issue_read_at is when the issue was last read to see whether
-- a person closed it. filing_since is when a filing under way began, so two never file one problem at once.
-- samples holds the problem's three newest different messages, which the issue quotes.
ALTER TABLE health_problem ADD COLUMN issue_ref text;
ALTER TABLE health_problem ADD COLUMN issue_url text;
ALTER TABLE health_problem ADD COLUMN filed_at timestamptz;
ALTER TABLE health_problem ADD COLUMN filed_by text;
ALTER TABLE health_problem ADD COLUMN noted jsonb;
ALTER TABLE health_problem ADD COLUMN noted_at timestamptz;
ALTER TABLE health_problem ADD COLUMN filing_tried_at timestamptz;
ALTER TABLE health_problem ADD COLUMN filing_since timestamptz;
ALTER TABLE health_problem ADD COLUMN issue_read_at timestamptz;
ALTER TABLE health_problem ADD COLUMN samples text[] NOT NULL DEFAULT '{}';
