-- What each grant of a run spent. A run that is taken up again after its grant was revoked gets another one, which
-- counts from $0, so the run's cost is the sum over its grants. expires_at tells them apart: a live grant keeps the one
-- it was made with, and the next one's is later. spent_usd is the greatest amount any answer of the HTTP Gateway said
-- for that grant, and null while nobody knows it.
CREATE TABLE IF NOT EXISTS run_service.run_grant (
    run_id text NOT NULL,
    expires_at timestamptz NOT NULL,
    spent_usd numeric(12, 6),
    PRIMARY KEY (run_id, expires_at)
);
-- run_cost.spent_usd is that sum, and null while the cost of any of them is not known. A row with a cost and no grant is
-- from before this table: its amount counts as one earlier grant, which ends at the row's issued_at.
COMMENT ON COLUMN run_service.run_cost.spent_usd IS
    'The sum over the run''s grants (run_grant), or null while nobody knows what one of them spent.';
