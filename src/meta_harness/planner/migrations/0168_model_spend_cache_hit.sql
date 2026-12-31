-- Whether the HTTP Gateway gave a call an answer it had kept for the same request, and asked no model
-- (meta_harness/call_provenance.py). Null for a call that got no answer, or for a row from before.
ALTER TABLE planner.model_spend ADD COLUMN IF NOT EXISTS cache_hit boolean;
