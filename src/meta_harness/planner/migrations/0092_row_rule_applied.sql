-- The row rule each users' table has in place (row_rules.apply), so a migrate leaves a table whose rule is unchanged
-- alone: making a rule again takes a lock that every query on the table waits behind, on every deploy.
CREATE TABLE IF NOT EXISTS row_rule_applied (
    relation text PRIMARY KEY,
    digest text NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT now()
);
