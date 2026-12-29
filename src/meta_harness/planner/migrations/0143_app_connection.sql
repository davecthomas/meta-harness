-- The apps a person connected to Muxxy, such as Claude Code (planner/connections.py, docs/specs/connect-apps.md).
-- A row is made when the person presses Allow, and stands once the app has traded its code (redeemed_at) until the
-- person disconnects it, their access ends, or it goes 30 days unused (ended_at, last_used_at). Muxxy keeps no
-- token: refresh_hash is the SHA-256 of the refresh token that works now, and previous_hash of the one before it,
-- which still works for a minute after rotated_at. client_hash is the SHA-256 of the client id the app traded its
-- code with: its refresh tokens work for no other. goals_made holds when each goal the app made was started, for
-- the limit on how many a person's apps make in a day. Its row rule lets each person read only their own
-- (row_rules.py).
CREATE TABLE IF NOT EXISTS planner.app_connection (
    id text PRIMARY KEY,
    owner text NOT NULL,
    app text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    redeemed_at timestamptz,
    last_used_at timestamptz,
    ended_at timestamptz,
    client_hash text,
    refresh_hash text,
    previous_hash text,
    rotated_at timestamptz,
    goals_made timestamptz[] NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS app_connection_owner ON planner.app_connection (lower(owner));
