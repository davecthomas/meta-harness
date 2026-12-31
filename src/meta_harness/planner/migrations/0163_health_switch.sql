-- The evaluator's name is stable. Each activation, including a rollback, gets a new identity.
ALTER TABLE planner.health_generation
    ADD COLUMN run_id uuid,
    ADD COLUMN switched_at timestamptz,
    ADD COLUMN trial_policy text;
