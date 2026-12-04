-- plan_only: approving the goal's plan creates its issues, and the goal then stops, paused, with nothing built
-- (VL-15197). Build this plan resumes it and clears this. Null or false for every other goal.
ALTER TABLE goal ADD COLUMN plan_only boolean;
