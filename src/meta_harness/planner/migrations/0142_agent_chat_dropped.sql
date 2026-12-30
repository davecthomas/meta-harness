-- What Agent Chat stored, dropped. No code reads or writes any of it: not this release's, and not the code that runs
-- beside this migration while a deploy restarts the services. A new database has no chatroom schema.
--
-- repo_guidance goes before repo_rule, the order in which the check of kept rules reads them (planner/lessons.py), so
-- the check and this migration never each hold the table the other waits for.
ALTER TABLE planner.repo_guidance DROP COLUMN IF EXISTS path;
-- Its rows refer to planner.repo_rule, so it goes before the rules do.
DROP TABLE IF EXISTS planner.repo_decision;
-- A person could decide a standard rule in its own words, and its row then took the origin `decision`. It is a standard
-- rule again: its key keeps a repo that took the rule out from being offered it again (0096).
UPDATE planner.repo_rule SET origin = 'standard' WHERE origin = 'decision' AND rule_key IS NOT NULL;
DELETE FROM planner.repo_rule WHERE origin = 'decision';
DROP SCHEMA IF EXISTS chatroom CASCADE;
-- The record of the row rules its tables had (row_rules.apply), which nothing else removes.
DELETE FROM planner.row_rule_applied WHERE relation LIKE 'chatroom.%';
