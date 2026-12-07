-- The prompts a model call used, each as name@digest (prompts.Prompt.used): a change in what calls cost or answer
-- can be traced to the text they were sent. Empty for a call sent text of its own.
ALTER TABLE planner.model_spend ADD COLUMN IF NOT EXISTS prompts text[];
