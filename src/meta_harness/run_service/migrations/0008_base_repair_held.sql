-- The outside system a commit's failed checks are held by (meta_harness/outside.py): they failed while that
-- system was down, so they are not counted as failing until they have run again after it recovered. Null for
-- every other commit, and for a row written before.

ALTER TABLE base_repair ADD COLUMN IF NOT EXISTS held_by text;
