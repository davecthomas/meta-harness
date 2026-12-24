-- The server a run's task sandbox is on, for every step that acts on that sandbox (run_service/run_server.py). Null is
-- the main server, as for every run from before this. Written before the run's files go out to that server.
ALTER TABLE run_service.run_cost ADD COLUMN IF NOT EXISTS server text;
ALTER TABLE run_service.run_cost ADD COLUMN IF NOT EXISTS server_address text;
-- A row here says that the run had a grant, so one with no cost counts the run's whole spend limit. The server is
-- written before the grant is issued. Such a row says no_grant until then, and the run cost nothing while it does.
ALTER TABLE run_service.run_cost ADD COLUMN IF NOT EXISTS no_grant boolean;
