-- The closing comment an issue's tracker took before it refused the close the comment explains (planner/closing.py).
-- The comment goes first, so no reader sees the issue closed without its reason. With it kept, the next sweep makes
-- the close alone and does not post the comment twice. Null: no such comment.
ALTER TABLE issue_link ADD COLUMN IF NOT EXISTS closing_said text;
