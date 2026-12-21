-- The pull request a pull request goal reviews and fixes (goal_types.PULL_REQUEST), by its URL. Empty for every other
-- goal. An open goal holds it alone: a second open goal for the same pull request is refused, even when two saves
-- race, since two tasks pushing to one branch would undo each other's fixes.
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS pull_request text;
CREATE UNIQUE INDEX IF NOT EXISTS goal_open_pull_request ON planner.goal (pull_request)
    WHERE pull_request IS NOT NULL AND status NOT IN ('met', 'canceled');
