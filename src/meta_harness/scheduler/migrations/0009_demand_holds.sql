-- The sandboxes alive and the work waiting as the last admission pass of the minute left them (scheduler/slots.py
-- record_demand). A pass runs only when something changed, so they hold until the next row's minute. Null in a row from
-- before, when a pass ran every few seconds: a minute with no row after it wanted none.
ALTER TABLE demand_minute ADD COLUMN last_alive integer;
ALTER TABLE demand_minute ADD COLUMN last_waiting integer;
