-- When a drain ends by itself. A deploy gives its drain this time, so one that failed or was canceled before the VM
-- restarted never leaves Muxxy starting nothing: an admission pass past it ends the drain. Null for a drain an admin
-- set, which only a person ends, and while nothing drains.

ALTER TABLE kill_switch ADD COLUMN drain_until timestamptz;
