-- Every goal has one owner, and a console user sees only their own (docs/technical-design.md, "Users"). A goal's
-- plans, tasks and events are its owner's.
--
-- A goal from before this keeps its history: its owner is its creator when that is a console user, and the
-- first admin otherwise (a goal a service made, or one whose creator is gone). With no admin, as in a new
-- deployment, it is its creator. Nothing is removed, and running this again changes nothing.
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS owner text;

UPDATE planner.goal g
SET owner = CASE
    WHEN EXISTS (SELECT 1 FROM planner.console_user u WHERE lower(u.email) = lower(g.created_by))
        THEN lower(g.created_by)
    ELSE COALESCE(
        (SELECT lower(email) FROM planner.console_user WHERE role = 'admin' ORDER BY invited_at, email LIMIT 1),
        lower(g.created_by)
    )
END
WHERE g.owner IS NULL;

CREATE INDEX IF NOT EXISTS goal_owner ON planner.goal (owner);
