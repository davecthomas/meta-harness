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
-- When the issue was found closed and how (done or wont_do, as its tracker says), so a close tied to a fix keeps
-- the problem filed and a recurrence reopens it. issue_missing_at: when the issue could not be found (deleted),
-- which offers filing it again; issue_read_error: why the last read failed, which slows reads to one a day.
ALTER TABLE health_problem ADD COLUMN issue_closed_at timestamptz;
ALTER TABLE health_problem ADD COLUMN issue_closed_as text;
ALTER TABLE health_problem ADD COLUMN issue_missing_at timestamptz;
ALTER TABLE health_problem ADD COLUMN issue_read_error text;
-- The last draft the model wrote, kept until the issue is filed so a retry never pays for another; when drafting
-- last failed; why the last filing failed; and when an automatic pass last left the problem unfiled.
ALTER TABLE health_problem ADD COLUMN draft jsonb;
ALTER TABLE health_problem ADD COLUMN draft_failed_at timestamptz;
ALTER TABLE health_problem ADD COLUMN filing_error text;
ALTER TABLE health_problem ADD COLUMN auto_seen_at timestamptz;
