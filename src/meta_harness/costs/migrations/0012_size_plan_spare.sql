-- The spare room the size was picked with, as a percent of the slots needed (costs/sizing.py with_spare). It has a
-- default, since the code from before it writes the row without it while a deploy runs both.
ALTER TABLE size_plan ADD COLUMN spare_percent integer NOT NULL DEFAULT 0;
