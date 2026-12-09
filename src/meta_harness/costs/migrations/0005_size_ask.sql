-- Each size an admin asked the VM to run at, from the Scale and cost page's Restart button (costs/restart.py).
-- A deploy applies the open ask, the newest one not yet settled, and counts its tries. It is settled done when
-- the planner starts on that size, failed after its last try, and replaced or canceled by a later ask.
CREATE TABLE size_ask (
    asked_at timestamptz PRIMARY KEY,
    machine_type text NOT NULL,
    asked_by text NOT NULL,
    tries integer NOT NULL DEFAULT 0,
    settled_at timestamptz,
    outcome text
);
