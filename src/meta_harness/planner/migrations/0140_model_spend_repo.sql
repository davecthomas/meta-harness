-- The repo a model call was about, as owner/name, for the Costs page's repo filter (meta_harness/costs/call_source.py). A
-- call of no goal or task, such as an Agent Chat turn, names its repo only here. Null for none, or for a row from before.
ALTER TABLE planner.model_spend ADD COLUMN IF NOT EXISTS repo text;
