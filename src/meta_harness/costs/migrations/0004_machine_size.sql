-- Each size the deployment's VM has run at, from the time it took effect: its machine type and its run slots
-- (MH_MAX_SANDBOXES), and the size before it. The cost charts draw a line at each change (costs/machine.py).
-- from_machine_type is null on the first size recorded, which changed nothing. slots is null on a machine
-- that sets no ceiling.
CREATE TABLE machine_size (
    changed_at timestamptz PRIMARY KEY,
    machine_type text NOT NULL,
    slots integer,
    from_machine_type text,
    from_slots integer,
    recorded_by text NOT NULL
);
