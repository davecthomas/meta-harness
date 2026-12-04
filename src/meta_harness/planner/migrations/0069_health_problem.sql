-- System health (VL-15200, docs/specs/system-health.md): each logged problem, by its signature, and each time a
-- service reported it, kept for a week. health_problem holds the problem's kind, priority and state, worked out
-- again at each sweep; health_sighting holds one row for each service_problem event; health_cursor is the last
-- event position read, so each event is counted once.
CREATE TABLE health_problem (
    signature text PRIMARY KEY,
    service text NOT NULL,
    logger text NOT NULL DEFAULT '',
    level text NOT NULL,
    path text NOT NULL DEFAULT '',
    line integer,
    message text NOT NULL,
    mark text,
    kind text NOT NULL DEFAULT 'defect',
    priority text NOT NULL DEFAULT 'normal',
    state text NOT NULL DEFAULT 'seen',
    -- What made a high problem high: lines (its counts, spread or hours), which fall only after a quiet day,
    -- or error (a scheduler or run service ERROR in the last day), which ends with that day.
    high_by text,
    -- When the lines last stopped holding, for a problem they made high.
    quiet_since timestamptz,
    first_seen timestamptz NOT NULL,
    last_seen timestamptz NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE health_sighting (
    signature text NOT NULL REFERENCES health_problem (signature) ON DELETE CASCADE,
    position bigint NOT NULL,
    at timestamptz NOT NULL,
    service text NOT NULL,
    level text NOT NULL,
    count integer NOT NULL,
    named text[] NOT NULL DEFAULT '{}',
    PRIMARY KEY (signature, position)
);
CREATE INDEX health_sighting_at ON health_sighting (at);

CREATE TABLE health_cursor (
    id integer PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    position bigint NOT NULL DEFAULT 0
);
INSERT INTO health_cursor (id, position) VALUES (1, 0);
