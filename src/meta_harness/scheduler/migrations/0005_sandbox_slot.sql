-- The slot each sandbox holds: one row per run, from when the run asks for its sandbox until the sandbox is removed.
-- It is a record: every ask is given at once, and nothing that starts waits for a row here.

CREATE TABLE sandbox_slot (
    run_id text PRIMARY KEY,
    -- Null for a sandbox that is of no task.
    task_id text,
    -- The Temporal workflow whose activity asked, null when none did.
    workflow_id text,
    asked_at timestamptz NOT NULL,
    -- Null until the scheduler gives the slot.
    given_at timestamptz,
    -- Null while the slot is held.
    released_at timestamptz,
    -- The memory limit the sandbox was started with.
    sandbox_limit_bytes bigint,
    -- The most memory the sandbox and its database used at once, null when it could not be read.
    sandbox_peak_bytes bigint,
    database_peak_bytes bigint
);

-- Each admission pass reads the slots held now: a few rows among 90 days of them.
CREATE INDEX sandbox_slot_held ON sandbox_slot (task_id) WHERE released_at IS NULL;

-- How many sandboxes the work wanted, one row per minute. Each admission pass keeps the larger of what the row has
-- and what it counts. A deploy's smoke task is left out.
CREATE TABLE demand_minute (
    minute timestamptz PRIMARY KEY,
    -- Slots held.
    alive integer NOT NULL,
    -- Queued tasks that waited for a slot and nothing else.
    waiting integer NOT NULL,
    -- Tasks in flight, between their runs too.
    in_flight integer NOT NULL,
    -- The most that could run at once then, null when it could not be read.
    slots integer,
    -- Whether a slot was a sandbox then (true) or a task in flight (false).
    by_sandbox boolean NOT NULL DEFAULT false
);
