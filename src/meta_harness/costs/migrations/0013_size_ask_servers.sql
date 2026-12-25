-- The servers that hold only task sandboxes an ask wants there to be, each name with its machine type, such as
-- {"mh-server-1": "e2-highmem-8"} (costs/restart.py ask_servers). Null for an ask for the VM's size, as every one
-- before this. An ask for servers has the VM's own machine type in machine_type, so code from before this column keeps
-- the VM at the size it runs.
ALTER TABLE size_ask ADD COLUMN servers jsonb;
