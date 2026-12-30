-- How the server stood when a change of that was last told (scheduler/servers.py tell_changes): one of `shown`'s states,
-- or removed. Null before the first.
ALTER TABLE server ADD COLUMN state text;
-- Since when it has not been Ready, by those states. Null while it is. After 30 minutes another server takes its place
-- (costs/autoscale.py).
ALTER TABLE server ADD COLUMN unready_since timestamptz;
