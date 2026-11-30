-- Whether the kill switch stopped the task. Every canceled workflow gives the same reason, so the reason cannot
-- tell this stop from another. While it is set, only a person's Retry or Start over, or another goal that takes
-- the issue, sends the task back to work.
ALTER TABLE task ADD COLUMN stopped_by_switch boolean NOT NULL DEFAULT false;
