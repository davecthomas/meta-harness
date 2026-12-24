-- Each time a task stopped: failed, review_unresolved or canceled (stop_steps/stops.py). The task's own row holds only
-- its last change, so a cancel, or a new start, took away why it had stopped before. A row is written in the
-- transaction that writes the status, under the task's row lock. A task that stopped before this table has none, and
-- code from before it writes none, so a reader builds what is missing from the task itself.
CREATE TABLE IF NOT EXISTS tasks.stop (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id text NOT NULL REFERENCES tasks.task (id) ON DELETE CASCADE,
    at timestamptz NOT NULL DEFAULT now(),
    status text NOT NULL,

    -- Why, as the task records it. reads_as is the row of the table of failures the stop falls in, which nothing
    -- writes yet. Two stops with one error_key are the same error: its cause and its words, with the ids, paths and
    -- numbers taken out.
    cause text,
    reason_kind text,
    reason_facts jsonb,
    reason text,
    reads_as text,
    error_key text,
    -- For a cancel: person, goal, issue_closed, switch, pull_request or muxxy, and who.
    ended_by text,
    ended_who text,

    -- The runs it stopped: more than one when attempts ran at once. limits is what each was allowed, by run id.
    runs jsonb NOT NULL DEFAULT '[]'::jsonb,
    limits jsonb NOT NULL DEFAULT '{}'::jsonb,
    -- The hash of the issue's words the task ran from (planner/copies.py issue_words).
    words text,
    -- The pull request it stopped at, that pull request's last commit, and its last commit that changed the work: one
    -- that only brings the base in does not count.
    pr_url text,
    head_sha text,
    work_sha text,

    -- What started the task again after it: a step, and who pressed it, muxxy or a person. Only answered_at for a task
    -- that code from before this table started again, which kept neither.
    answered_by text,
    answered_who text,
    answered_at timestamptz,
    -- A step a person pressed that starts the task later, such as Edit the issue.
    pressed_step text,
    pressed_at timestamptz,
    -- A split of the task's issue that is under way: when it began, and the attempt that began it. Only that attempt
    -- ends it.
    splitting_at timestamptz,
    splitting_id text,
    -- When a sysadmin said that what caused this error is fixed.
    fixed_at timestamptz
);
CREATE INDEX IF NOT EXISTS stop_of_task ON tasks.stop (task_id, id DESC);
CREATE INDEX IF NOT EXISTS stop_of_error ON tasks.stop (error_key);

-- Who asked for the task's cancel, kept from the press until its run has ended and the stop is written. words: the
-- hash of the issue's title and body the task was last made from. pull_head and pull_work: where the pull request in
-- pr_url stands, as the last status that named it said: its last commit, and its last one that changed the work.
-- head_sha stays the commit it opened at.
ALTER TABLE tasks.task ADD COLUMN IF NOT EXISTS cancel_by text;
ALTER TABLE tasks.task ADD COLUMN IF NOT EXISTS cancel_who text;
ALTER TABLE tasks.task ADD COLUMN IF NOT EXISTS words text;
ALTER TABLE tasks.task ADD COLUMN IF NOT EXISTS pull_head text;
ALTER TABLE tasks.task ADD COLUMN IF NOT EXISTS pull_work text;
