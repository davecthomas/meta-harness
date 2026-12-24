-- The added server a run's task sandbox is on, for every step that acts on that sandbox (run_service/run_server.py).
-- A run on the main server has no row here, and neither has any run from before this.
CREATE TABLE run_server (
    run_id text PRIMARY KEY,
    server text NOT NULL,
    -- Where that server's sandbox agent answers.
    server_address text NOT NULL,
    -- When this was written: before anything of the run went there.
    placed_at timestamptz NOT NULL DEFAULT now(),
    -- When its sandbox first answered there. Until then no work of the run is there, and a start that fails gives it a
    -- place on another server.
    started_at timestamptz
);
