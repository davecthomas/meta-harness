-- The size of VM the work's demand calls for, as the planner last worked it out (costs/sizing.py, costs/autoscale.py).
-- One row, or none while no day of demand is recorded. The need for another size reads it, so no page works it out.
CREATE TABLE size_plan (
    id integer PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    -- The size picked: the one the VM runs when a smaller one would do but some day has no record yet.
    machine_type text NOT NULL,
    -- That smaller size, which is picked once every day is recorded. Null when none waits for that.
    later_machine_type text,
    slots_needed integer NOT NULL,
    -- The days the slots needed came from, oldest first: [{"day": "2026-12-04", "demand": 14}].
    days jsonb NOT NULL,
    -- How many days wanted more than the slots needed, and how many of those count: two next to each other count once.
    days_above integer NOT NULL,
    counted_above integer NOT NULL,
    -- How many days were read, and how many of them have a record.
    days_read integer NOT NULL,
    days_recorded integer NOT NULL,
    -- The settings it was worked out by: how long a level must hold, and on how many days.
    minutes integer NOT NULL,
    repeat_days integer NOT NULL,
    worked_out_at timestamptz NOT NULL
);
