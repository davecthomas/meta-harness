-- What a change to Muxxy's own repo waits for, and the approval it was given (tasks/approvals.py). One row for each
-- task whose pull request waited for a person or was approved by one. The merge reads it (run_service/change_gate.py),
-- so nothing the workflow or a caller says stands in for it.
CREATE TABLE IF NOT EXISTS tasks.approval (
    task_id text PRIMARY KEY REFERENCES tasks.task (id) ON DELETE CASCADE,
    -- open (nothing decided), waiting, approved, sent_back or merged.
    state text NOT NULL DEFAULT 'open',
    -- The pull request the state is about.
    pr_url text NOT NULL DEFAULT '',

    -- What waits: who may approve it (sysadmin or trusted) and why, as planner/change_authors.py works it out, whose
    -- change it is, and the commit and files the approver is shown.
    needs text NOT NULL DEFAULT '',
    why text NOT NULL DEFAULT '',
    authors text[] NOT NULL DEFAULT '{}',
    head_sha text NOT NULL DEFAULT '',
    files jsonb NOT NULL DEFAULT '[]'::jsonb,
    protected_files text[] NOT NULL DEFAULT '{}',
    waits_since timestamptz,

    -- The last approval: who gave it and as what (sysadmin, trusted, operator_key or owner), whether it was YOLO, the
    -- commit they read, the paths it changed and a hash of the issue's words then.
    approved_by text,
    approved_as text,
    yolo boolean NOT NULL DEFAULT false,
    approved_at timestamptz,
    approved_head text NOT NULL DEFAULT '',
    approved_paths text[] NOT NULL DEFAULT '{}',
    approved_words text NOT NULL DEFAULT '',
    -- Why it stands no longer, and the files that changed since it was given.
    ended_at timestamptz,
    ended_why text NOT NULL DEFAULT '',
    changed_since text[] NOT NULL DEFAULT '{}',

    -- The last time an approver sent the change back, with what they wrote. No agent's prompt reads it.
    sent_back_at timestamptz,
    sent_back_by text,
    sent_back_comment text NOT NULL DEFAULT '',

    -- When an approver last asked for a new review round: a review from before it does not stand in for that round.
    round_asked_at timestamptz,
    -- Everyone other than a sysadmin whose own review findings a fix run was given. Their words are in the change, so
    -- they are among its authors.
    steered_by text[] NOT NULL DEFAULT '{}',
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Each commit Muxxy itself pushed to a task's branch on its own repo, with the commit it built on: '' for a new
-- branch (tasks/pushes.py). A commit on the pull request that these do not lead to is someone else's push.
CREATE TABLE IF NOT EXISTS tasks.pushed (
    task_id text NOT NULL REFERENCES tasks.task (id) ON DELETE CASCADE,
    head_sha text NOT NULL,
    before_sha text NOT NULL DEFAULT '',
    pushed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (task_id, head_sha)
);
