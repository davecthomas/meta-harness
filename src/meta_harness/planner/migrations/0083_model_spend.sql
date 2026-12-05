-- What each model call Muxxy's services make costs, one row a call: the totals the spend limits read
-- (meta_harness/spend.py). A run's own calls are counted by its grant and are not here.
CREATE TABLE IF NOT EXISTS planner.model_spend (
    id bigserial PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    purpose text NOT NULL,
    payer text,
    model text,
    usd numeric NOT NULL
);
CREATE INDEX IF NOT EXISTS model_spend_at ON planner.model_spend (at);
