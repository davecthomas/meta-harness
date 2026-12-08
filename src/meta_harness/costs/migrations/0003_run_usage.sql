-- What each run used, harvested from its events for the Costs page's comparison (costs/compare.py): when it
-- started and ended, its tier, and its tokens by the model that answered. A run is its run id and its
-- workflow's number: a task sent back numbers its runs from 1 again in a new workflow. A row holds a run id,
-- which names its task, and only an admin's comparison reads it, as the deployment.
CREATE TABLE run_span (
    run_id text NOT NULL,
    workflow integer NOT NULL DEFAULT 1,
    tier text,
    first_at timestamptz NOT NULL,
    last_at timestamptz NOT NULL,
    finished boolean NOT NULL DEFAULT false,
    PRIMARY KEY (run_id, workflow)
);

CREATE INDEX run_span_last_at ON run_span (last_at);

CREATE TABLE run_tokens (
    run_id text NOT NULL,
    workflow integer NOT NULL DEFAULT 1,
    engine text NOT NULL,
    model text NOT NULL,
    input_tokens bigint NOT NULL DEFAULT 0,
    output_tokens bigint NOT NULL DEFAULT 0,
    cached_input_tokens bigint NOT NULL DEFAULT 0,
    cache_write_5m_tokens bigint NOT NULL DEFAULT 0,
    cache_write_1h_tokens bigint NOT NULL DEFAULT 0,
    usd numeric(14, 6) NOT NULL DEFAULT 0,
    PRIMARY KEY (run_id, workflow, engine, model)
);
