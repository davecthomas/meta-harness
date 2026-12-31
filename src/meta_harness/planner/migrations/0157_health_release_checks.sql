-- Commit ancestry is immutable. Forget the answers with the deploy window.
ALTER TABLE planner.health_deploy ADD COLUMN fix_checks jsonb NOT NULL DEFAULT '{}';
