-- How the stage a goal stops after ended, while the goal waits there (planner/goal_types.py): reviewed, when its
-- document's review found nothing that blocks, or accepted, when its owner took the document as it is. Null for every
-- other goal. A goal that stopped after its plan reads planned from its plan's approval, as before.
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS stage_ending text;
-- For a goal accepted as it is: how many findings that block its review left open, as "Accepted with N open findings"
-- says. Null for every other goal.
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS stage_open_findings integer;

-- A goal's document, reviewed before it is planned (planner/document_review.py): one row for each version of the
-- document reviewed, as the review run keeps them (planner/review_run.py).
CREATE TABLE IF NOT EXISTS planner.document_review (
    goal_id text NOT NULL REFERENCES planner.goal (id),
    -- The version it read: the hash of the document's text, and nothing else.
    version text NOT NULL,
    -- Which review of the goal's document this is, from 1, across every review of it.
    round integer NOT NULL,
    task_id text,
    -- The candidate that reviews, harness:<profile>/<engine>:<model>.
    reviewer text NOT NULL,
    -- running, done, partial (its run ended early, with the findings it had), failed, canceled.
    state text NOT NULL,
    summary text NOT NULL DEFAULT '',
    -- Each finding: id, kind, severity (blocking or advice), says, change, asks, tasks, line, status.
    findings jsonb NOT NULL DEFAULT '[]',
    -- Where Muxxy read the text: the commit of the file, the issue's update time, or the upload. It never makes a
    -- new version.
    read_from text NOT NULL DEFAULT '',
    -- Who asked for the review. Empty: the planner, by itself.
    asked_by text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (goal_id, version)
);
