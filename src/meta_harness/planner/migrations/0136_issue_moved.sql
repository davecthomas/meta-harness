-- Created by Muxxy in run t-d05284099051:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

-- The issues another goal took from a goal (store.move_link): the goal that lost the issue, and when. Which goal has
-- the issue now is read from issue_link each time, so an issue that moves twice points to the goal that has it.
CREATE TABLE IF NOT EXISTS planner.issue_moved (
    goal_id TEXT NOT NULL,
    ref TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    repo TEXT NOT NULL DEFAULT '',
    moved_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (goal_id, ref)
);

-- Past goals: for each issue_joined event whose issue is now linked to a different goal, the event's goal lost it.
-- Events are read as migration 0007 reads them, only when the events table exists and can be read.
DO $$
BEGIN
    IF to_regclass('events.event') IS NOT NULL AND has_table_privilege('events.event', 'SELECT') THEN
        INSERT INTO planner.issue_moved (goal_id, ref, title, repo, moved_at)
        SELECT j.goal_id, j.ref, COALESCE(l.title, ''), l.repo, j.joined_at
        FROM (
            SELECT e.payload ->> 'goal_id' AS goal_id, e.payload ->> 'ref' AS ref, max(e.time_utc) AS joined_at
            FROM events.event e
            WHERE e.event_type = 'issue_joined'
            GROUP BY 1, 2
        ) j
        JOIN planner.issue_link l ON l.ref = j.ref AND l.goal_id <> j.goal_id
        ON CONFLICT (goal_id, ref) DO NOTHING;
    END IF;
END
$$;
