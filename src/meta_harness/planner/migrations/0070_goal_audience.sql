-- audience: who the goal is for. 'sysadmin' is a sysadmin goal: owned by `system`, made by Muxxy's own code to
-- fix a problem it logged (docs/specs/system-health.md, Sysadmin goals), and seen only by a sysadmin. Null for
-- every goal a person makes, which its owner alone sees.
ALTER TABLE planner.goal ADD COLUMN audience text;
