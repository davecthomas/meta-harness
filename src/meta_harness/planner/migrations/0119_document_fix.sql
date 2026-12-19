-- A spec goal's document, fixed in a pull request as a review of it asked (planner/document_improve.py): one row for
-- each review that left a fix, so Muxxy files one fix issue for each, never a second.
CREATE TABLE IF NOT EXISTS planner.document_fix (
    goal_id text NOT NULL REFERENCES planner.goal (id),
    -- The review this fix settles: its round, which counts every review of the goal's document from 1, and the
    -- version of the document it read (planner.document_review).
    round integer NOT NULL,
    version text NOT NULL,
    -- The fix issue, once filed, and its task, once made.
    ref text,
    task_id text,
    -- The one file the pull request edits: the document's own file, or a new file in the goal's first repo.
    repo text NOT NULL,
    path text NOT NULL,
    -- The ids of the review's findings the fix was given: each open one with a fix or a question.
    finding_ids jsonb NOT NULL DEFAULT '[]',
    -- For an epic, an issue or an upload: the document as Muxxy read it, which the run's first commit adds as a new
    -- file before the fixes. Null for a file in a repo, which the pull request edits in place.
    seed text,
    -- filing (the issue is being filed), running (its task is under way), landed (its pull request merged), ended
    -- (its pull request closed, or its task failed or was canceled: why says so), or left (its goal moved past it).
    state text NOT NULL DEFAULT 'filing',
    why text NOT NULL DEFAULT '',
    pr_url text NOT NULL DEFAULT '',
    -- When the pull request got its comment with the questions left for the author, and an epic or issue its link.
    told_at timestamptz,
    -- Who asked for it. Empty: the planner, by itself.
    asked_by text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (goal_id, round)
);
-- The run service finds a task's fix by its task: the file its first commit adds, and the one file it may merge.
CREATE INDEX IF NOT EXISTS document_fix_task ON planner.document_fix (task_id);
CREATE INDEX IF NOT EXISTS document_fix_ref ON planner.document_fix (ref);
