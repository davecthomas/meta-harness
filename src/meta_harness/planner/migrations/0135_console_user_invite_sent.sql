-- Created by Muxxy in run t-baca2cb7f43b:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- When the invite email was last copied and a draft opened from the console's invite dialog (planner/users.py
-- invite_sent). Muxxy can't see the sysadmin's mailbox, so this is the press, not the delivery. Null until then.
-- Invites from before this column count as sent, so none of them floods Needs you.
ALTER TABLE planner.console_user ADD COLUMN IF NOT EXISTS invite_sent_at timestamptz;
UPDATE planner.console_user SET invite_sent_at = invited_at WHERE invite_sent_at IS NULL;
