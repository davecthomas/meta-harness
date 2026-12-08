-- What each run used, harvested from its events for the Costs page's comparison (costs/compare.py): when it
-- started and ended, its tier, and its tokens by the model that answered. A row names a run and no goal or
-- task, and only an admin's comparison reads it.
CREATE TABLE run_span (
    run_id text PRIMARY KEY,
    tier text,
    first_at timestamptz NOT NULL,
    last_at timestamptz NOT NULL
);

CREATE INDEX run_span_first_at ON run_span (first_at);

CREATE TABLE run_tokens (
    run_id text NOT NULL,
    engine text NOT NULL,
    model text NOT NULL,
    input_tokens bigint NOT NULL DEFAULT 0,
    output_tokens bigint NOT NULL DEFAULT 0,
    cached_input_tokens bigint NOT NULL DEFAULT 0,
    cache_write_5m_tokens bigint NOT NULL DEFAULT 0,
    cache_write_1h_tokens bigint NOT NULL DEFAULT 0,
    usd numeric(14, 6) NOT NULL DEFAULT 0,
    PRIMARY KEY (run_id, engine, model)
);
