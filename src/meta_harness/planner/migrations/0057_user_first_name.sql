-- A user's first name, as Google gives it at sign-in (planner/users.py). The invite email signs off with the
-- inviter's. Empty until the user signs in once after this change.
ALTER TABLE planner.console_user ADD COLUMN IF NOT EXISTS first_name text;
