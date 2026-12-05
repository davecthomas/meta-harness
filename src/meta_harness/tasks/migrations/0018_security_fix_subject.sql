-- The refused change that took the task's fix run (run_service/security_review.py take_fix): asked again for
-- that change, as on a retried activity or a merge asked for again at the same commit, the task still has it.
ALTER TABLE task ADD COLUMN security_fix_subject text;
