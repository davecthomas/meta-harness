-- Created by the meta-harness in run t-ba1a664db2c1:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- The events a source has counted, so a harvest can read back over a margin below its position and count an
-- event that committed late once. Rows older than the margin are removed as the position moves.
CREATE TABLE counted_event (
    source text NOT NULL,
    event_id text NOT NULL,
    position bigint NOT NULL,
    PRIMARY KEY (source, event_id)
);
