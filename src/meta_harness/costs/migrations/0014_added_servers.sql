-- The servers that hold only task sandboxes, in what is kept of the servers' size (costs/machine.py) and of the size the
-- work needs (costs/sizing.py).

-- The added servers there were from this change on: {"mh-server-1": {"machine_type": "e2-highmem-8", "slots": 7}}. slots
-- of the row is then the total, the main server's and theirs, and machine_type stays the main server's. Null on a row
-- from before added servers, and for a change with none.
ALTER TABLE machine_size ADD COLUMN servers jsonb;

-- How many added servers the work's demand calls for, and the most the limit on their cost allows. Null when either is
-- not known, as in a row written by the code from before this.
ALTER TABLE size_plan ADD COLUMN servers_wanted integer;
ALTER TABLE size_plan ADD COLUMN servers_allowed integer;
