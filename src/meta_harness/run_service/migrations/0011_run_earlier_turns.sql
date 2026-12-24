-- The turns of a run's earlier goes. A run taken up again after its harness server is gone goes on under the same id on a
-- new server, which counts from none. turns holds what that server counts, and earlier_turns the sum of those before
-- it. Null for a run that only one server ran. The run's record adds the two (run_service/task_activities.py
-- _insert_run).
ALTER TABLE run_service.run_cost ADD COLUMN IF NOT EXISTS earlier_turns integer;
