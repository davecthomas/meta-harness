-- No plan, no start (docs/technical-design.md, "Creating a goal"): a goal is active only once its plan is approved. A goal
-- made under way before the rule, with no approved plan, is planned now: its running tasks go on, and the planner
-- starts its first planning run. Then every row is held to the rule, by any code.
UPDATE planner.goal
    SET status = 'planning', planned = true, updated_at = now()
    WHERE status = 'active' AND plan_approved_at IS NULL;
ALTER TABLE planner.goal
    ADD CONSTRAINT goal_active_has_plan CHECK (status <> 'active' OR plan_approved_at IS NOT NULL) NOT VALID;
ALTER TABLE planner.goal VALIDATE CONSTRAINT goal_active_has_plan;
