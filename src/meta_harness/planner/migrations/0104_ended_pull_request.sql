-- Each pull request whose end, merged or closed without merging, a sweep has recorded as an event, keyed by the pull
-- request with its task beside it. pull_request_end kept one end per task, so a task reopened or started over, whose
-- second pull request is its own, had that one's end dropped and its pull request read again on every sweep. The old
-- table stays until no running code reads it.
CREATE TABLE IF NOT EXISTS ended_pull_request (
    pr_url text NOT NULL,
    task_id text NOT NULL,
    outcome text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (pr_url, task_id)
);
CREATE INDEX IF NOT EXISTS ended_pull_request_task ON ended_pull_request (task_id);

-- An end recorded by task names no pull request. Each such task's recorded end events say which pull requests
-- ended, so they are kept by pull request here. A task with none stays in pull_request_end alone, which the sweep
-- reads for a task this table has nothing of.
DO $$
BEGIN
    IF to_regclass('events.event') IS NOT NULL AND has_table_privilege('events.event', 'SELECT') THEN
        INSERT INTO ended_pull_request (pr_url, task_id, outcome, recorded_at)
        SELECT DISTINCT ON (e.payload ->> 'pr_url', e.task_id)
            e.payload ->> 'pr_url',
            e.task_id,
            CASE e.event_type WHEN 'pull_request_merged' THEN 'merged' ELSE 'closed' END,
            o.recorded_at
        FROM pull_request_end o
        JOIN events.event e ON e.task_id = o.task_id
        WHERE e.event_type IN ('pull_request_merged', 'pull_request_closed')
          AND COALESCE(e.payload ->> 'pr_url', '') <> ''
        ORDER BY e.payload ->> 'pr_url', e.task_id, e.position DESC
        ON CONFLICT DO NOTHING;
    END IF;
END
$$;

-- A closed issue's follow-ups are looked at once (planner/follow_ups.py). An issue opened again goes back to work,
-- and its next close is looked at too, for the pull requests merged since this time only: those merged before it
-- were looked at already.
ALTER TABLE issue_link ADD COLUMN IF NOT EXISTS follow_ups_since timestamptz;
