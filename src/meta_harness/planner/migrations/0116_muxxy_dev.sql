-- A Muxxy dev: a user a sysadmin lets steer the agents that change Muxxy's own code (planner/muxxy_devs.py). Only
-- a Muxxy dev or an admin names Muxxy's own repo for a goal, and such a goal takes in only a Muxxy dev's issues.
-- The role column keeps admin and user: what an admin may do is unchanged, and a Muxxy dev is a user otherwise.
ALTER TABLE planner.console_user ADD COLUMN IF NOT EXISTS muxxy_dev boolean NOT NULL DEFAULT false;
