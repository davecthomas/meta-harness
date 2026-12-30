-- The servers task sandboxes run on: the main server, named control, and each server that holds only task sandboxes.
-- The scheduler asks each how it is every 15 seconds and keeps the answer here (scheduler/servers.py).

CREATE TABLE server (
    name text PRIMARY KEY,
    -- Where its sandbox agent answers. Null for the main server, which has none.
    address text,
    machine_type text NOT NULL DEFAULT '',
    -- The most task sandboxes it holds at once. Null while it has not said, and for a main server with no limit.
    room integer,
    -- The commit it runs. A server that runs another one than the main server gets no new run.
    commit text NOT NULL DEFAULT '',
    -- Whether a run may start on it, and why not.
    ready boolean NOT NULL DEFAULT false,
    why text NOT NULL DEFAULT '',
    disk_free_bytes bigint,
    disk_bytes bigint,
    created_at timestamptz NOT NULL DEFAULT now(),
    -- When it last answered. Null until it has.
    answered_at timestamptz,
    -- The first and the last of the looks that failed since then. Null once one is answered.
    silent_since timestamptz,
    silent_at timestamptz,
    -- The runs that have a container on it, as it last said, and each that gave its place there back since. Null when it
    -- does not say.
    holds text[],
    -- When a task sandbox last failed to start on it. It gets no run for a few minutes after that.
    start_failed_at timestamptz,
    -- Since when it gets no new run because it is being removed.
    emptying_at timestamptz,
    removed_at timestamptz
);

-- The server a run's sandbox is on. Null is the main server, as for every row from before this. A run that waits and
-- names one was on that server when it stopped answering: it is next in line, for a place on another.
ALTER TABLE sandbox_slot ADD COLUMN server text;
-- The servers a run's sandbox did not start on. The run gets no other place there, so a cause of its own never sends it
-- from one to the next and back.
ALTER TABLE sandbox_slot ADD COLUMN not_on text[] NOT NULL DEFAULT '{}';
