-- Whether the ask waits for a quiet moment: a deploy applies it only when no sandbox is alive (costs/restart.py
-- for_deploy). An ask from the Restart button does not wait, so its deploy waits for the sandboxes alive.

ALTER TABLE size_ask ADD COLUMN when_quiet boolean NOT NULL DEFAULT false;
