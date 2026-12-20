-- What the console tells one person once, on the first page they open on any device (planner/notices.py): the
-- celebration of a milestone, such as their first merged pull request, or a notice they close. A row is due until
-- seen_at, when the console showed it or the person closed it. key makes it once for its owner: a milestone's
-- kind, or a kind and what it is about. link and facts are what its line names. Its row rule lets each person read
-- only their own (row_rules.py).
CREATE TABLE IF NOT EXISTS planner.user_notice (
    owner text NOT NULL,
    key text NOT NULL,
    kind text NOT NULL,
    link text NOT NULL DEFAULT '',
    facts jsonb NOT NULL DEFAULT '{}',
    due_at timestamptz NOT NULL DEFAULT now(),
    seen_at timestamptz,
    PRIMARY KEY (owner, key)
);

-- How far the milestones pass has read the event log (planner/milestones.py): one row.
CREATE TABLE IF NOT EXISTS planner.milestone_read (
    one boolean PRIMARY KEY DEFAULT true CHECK (one),
    position bigint NOT NULL
);

-- No milestone reached before this release is celebrated. The pass starts after the newest event, and each
-- person's first merged pull request and first goal met up to there are kept as seen already. A goal is a person's
-- by its owner, or its creator where it names none; a sysadmin goal is Muxxy's own work and nobody's milestone. A
-- merge names its goal in its tags when the goal sweep recorded it, and otherwise through its task. A database
-- with no events yet, such as a new one, starts from the first event.
DO $$
BEGIN
    IF to_regclass('events.event') IS NULL OR NOT has_table_privilege('events.event', 'SELECT') THEN
        INSERT INTO planner.milestone_read (position) VALUES (0) ON CONFLICT DO NOTHING;
        RETURN;
    END IF;
    INSERT INTO planner.milestone_read (position)
    SELECT COALESCE(max(position), 0) FROM events.event
    ON CONFLICT DO NOTHING;

    INSERT INTO planner.user_notice (owner, key, kind, seen_at)
    SELECT DISTINCT lower(trim(COALESCE(NULLIF(g.owner, ''), g.created_by))), 'first_goal_met', 'first_goal_met', now()
    FROM events.event e
    JOIN planner.goal g ON g.id = COALESCE(NULLIF(e.payload ->> 'goal_id', ''), e.tags ->> 'goal_id')
    WHERE e.event_type = 'goal_met'
      AND e.position <= (SELECT position FROM planner.milestone_read)
      AND g.audience IS DISTINCT FROM 'sysadmin'
      AND trim(COALESCE(NULLIF(g.owner, ''), g.created_by, '')) <> ''
    ON CONFLICT DO NOTHING;

    IF to_regclass('tasks.task') IS NOT NULL AND has_table_privilege('tasks.task', 'SELECT') THEN
        INSERT INTO planner.user_notice (owner, key, kind, seen_at)
        SELECT DISTINCT lower(trim(COALESCE(NULLIF(g.owner, ''), g.created_by))), 'first_merge', 'first_merge', now()
        FROM events.event e
        LEFT JOIN tasks.task t ON t.id = e.task_id
        JOIN planner.goal g ON g.id = COALESCE(NULLIF(e.tags ->> 'goal_id', ''), t.goal_id)
        WHERE e.event_type = 'pull_request_merged'
          AND e.position <= (SELECT position FROM planner.milestone_read)
          AND g.audience IS DISTINCT FROM 'sysadmin'
          AND trim(COALESCE(NULLIF(g.owner, ''), g.created_by, '')) <> ''
        ON CONFLICT DO NOTHING;
    END IF;
END
$$;
