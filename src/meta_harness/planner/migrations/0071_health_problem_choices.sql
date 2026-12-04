-- System health's Health page (VL-15202, docs/specs/system-health.md): what a sysadmin chose for a problem.
-- kind_chosen is the kind a sysadmin set on its row, which every sweep keeps for the signature in place of the
-- rules' kind. A dismissal holds until dismissed_until, or for good when that is empty, with its reason.
-- A problem with a chosen kind, or dismissed for good, is kept past the week, so the choice outlives a quiet spell.
ALTER TABLE health_problem ADD COLUMN kind_chosen text;
ALTER TABLE health_problem ADD COLUMN kind_chosen_by text;
ALTER TABLE health_problem ADD COLUMN dismissed_for text;
ALTER TABLE health_problem ADD COLUMN dismissed_until timestamptz;
ALTER TABLE health_problem ADD COLUMN dismissed_reason text;
ALTER TABLE health_problem ADD COLUMN dismissed_by text;
ALTER TABLE health_problem ADD COLUMN dismissed_at timestamptz;
