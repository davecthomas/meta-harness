-- The spare room the size was picked with, as a percent of the slots needed (costs/sizing.py with_spare). It has a
-- default for a row that the code from before it adds while a deploy runs both. That code writes over a row without
-- touching this column, so for those seconds a row may hold this spare beside a size picked with none, until the next
-- pass writes both.
ALTER TABLE size_plan ADD COLUMN spare_percent integer NOT NULL DEFAULT 0;
