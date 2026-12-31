-- Keep the applied task disposition separate from the operator's individual
-- issue reviews. Store fingerprints, not copies of the tasks or their inputs.
CREATE TABLE planner.health_repair_exemption (
    source text PRIMARY KEY,
    evidence text NOT NULL,
    applied_by uuid NOT NULL
);

-- Dispatch needs just one task's inputs, including a plan still in flight.
-- Read with the caller's row rules, as the full repair inventory does.
CREATE VIEW planner.health_repair_inputs WITH (security_invoker = true) AS
    SELECT plan_task_id AS task_id, i->>'ref' AS ref
    FROM planner.goal CROSS JOIN LATERAL jsonb_array_elements(plan_issues) i
    UNION ALL
    SELECT p.task_id, i->>'ref'
    FROM planner.plan p CROSS JOIN LATERAL jsonb_array_elements(p.issues) i
    UNION ALL
    SELECT r.task_id, i->>'ref'
    FROM planner.plan_review r JOIN planner.plan p USING (goal_id, version)
    CROSS JOIN LATERAL jsonb_array_elements(p.issues) i
    UNION ALL
    SELECT task_id, ref FROM planner.issue_link;
