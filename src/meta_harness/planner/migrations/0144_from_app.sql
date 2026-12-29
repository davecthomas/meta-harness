-- The connected app a person acted through, by the name it gave itself (work.from_app, docs/specs/connect-apps.md):
-- when they created the goal, made the plan version, or approved the plan (kept on the approval's claim, for a planner
-- that restarts under it). Null when they did it in Muxxy.
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS created_by_app text;
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS approving_app text;
ALTER TABLE planner.plan ADD COLUMN IF NOT EXISTS created_by_app text;
