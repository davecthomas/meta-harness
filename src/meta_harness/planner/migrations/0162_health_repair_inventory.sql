-- A historical link identifies work. It is not a receipt for a live command.
ALTER TABLE planner.health_repair_issue ADD COLUMN inventory_run uuid;

-- A Send press covers only the next attempt of the tasks the operator sent back.
ALTER TABLE planner.health_repair_task ADD COLUMN sent_attempt jsonb;

-- The source and its evidence are fingerprints, not copies of task or goal data.
-- A NULL key means an explicit decision that the work is unrelated. It has
-- no effect on the live gates until a switch includes the reviewed source.
CREATE TABLE planner.health_repair_review (
    source text NOT NULL,
    evidence text NOT NULL,
    scoped_key text,
    actor text NOT NULL,
    decided_at timestamptz NOT NULL,
    applied_by uuid,
    PRIMARY KEY (source, evidence)
);
CREATE UNIQUE INDEX health_repair_applied ON planner.health_repair_review (source)
    WHERE applied_by IS NOT NULL;
