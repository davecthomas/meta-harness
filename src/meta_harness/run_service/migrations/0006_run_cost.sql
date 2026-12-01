-- Created by the meta-harness in run t-412211533eb4:run-1 on harness:pi-careful/claude:claude-opus-5-5.

-- What each run's grant spent, kept from the first answer of the HTTP Gateway that said it (run_service/activities.py,
-- _revoke_grant). Once a grant is revoked the gateway answers $0 for it, so a second revoke, or a revoke whose
-- reply was lost and repeated, reads the cost here. A row is written before the grant is issued, with spent_usd
-- null: a run with a row and no cost had a grant whose spend nobody learned, and it counts its whole spend limit.
-- spent_usd only rises: a later, lower answer never replaces it.

CREATE TABLE run_cost (
    run_id text PRIMARY KEY,
    spent_usd numeric(12, 6),
    issued_at timestamptz NOT NULL DEFAULT now(),
    learned_at timestamptz
);
