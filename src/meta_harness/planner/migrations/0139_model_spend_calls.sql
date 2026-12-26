-- Which model call each row is, one row for each try that was sent (meta_harness/spend.py): the HTTP Gateway's id for
-- the request, the model that answered with its exact version, and what became of it. status: answered, failed or lost.
-- event: the Muxxy event the call's cost is recorded on. goal_id, task_id: what the work was about, for work that knew.
-- No column holds a prompt, an answer, an error's text or a name (meta_harness/call_provenance.py). A row from before
-- these columns has none of them.
ALTER TABLE planner.model_spend ADD COLUMN IF NOT EXISTS request_id text;
ALTER TABLE planner.model_spend ADD COLUMN IF NOT EXISTS provider text;
ALTER TABLE planner.model_spend ADD COLUMN IF NOT EXISTS model_version text;
ALTER TABLE planner.model_spend ADD COLUMN IF NOT EXISTS served_by text;
ALTER TABLE planner.model_spend ADD COLUMN IF NOT EXISTS response_id text;
ALTER TABLE planner.model_spend ADD COLUMN IF NOT EXISTS fell_back boolean;
ALTER TABLE planner.model_spend ADD COLUMN IF NOT EXISTS status text;
ALTER TABLE planner.model_spend ADD COLUMN IF NOT EXISTS event text;
ALTER TABLE planner.model_spend ADD COLUMN IF NOT EXISTS goal_id text;
ALTER TABLE planner.model_spend ADD COLUMN IF NOT EXISTS task_id text;
CREATE INDEX IF NOT EXISTS model_spend_request ON planner.model_spend (request_id);
CREATE INDEX IF NOT EXISTS model_spend_goal ON planner.model_spend (goal_id);
