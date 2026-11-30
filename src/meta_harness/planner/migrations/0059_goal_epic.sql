-- The epic a goal's plan makes for its tasks to go under. create_epic: whether to make one, as chosen when the
-- goal was created; null for a goal that was not asked, which makes one only when it has a specification.
-- epic_ref: the epic Muxxy made, so it is told from a parent someone picked. epic_closed_at: when it was moved
-- to done, after the goal was met.
ALTER TABLE goal ADD COLUMN create_epic boolean;
ALTER TABLE goal ADD COLUMN epic_ref text;
ALTER TABLE goal ADD COLUMN epic_closed_at timestamptz;
CREATE INDEX goal_epic_ref ON goal (epic_ref) WHERE epic_ref IS NOT NULL;
