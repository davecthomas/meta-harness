-- No plan, no start (docs/specs/no-plan-no-start.md): a goal is active only once its plan is approved. Added NOT
-- VALID, so a row from before the rule stands; every write from here on is held to it, by any code.
ALTER TABLE planner.goal
    ADD CONSTRAINT goal_active_has_plan CHECK (status <> 'active' OR plan_approved_at IS NOT NULL) NOT VALID;
