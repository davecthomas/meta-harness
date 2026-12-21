-- What decides whether a Muxxy dev's change to Muxxy's own repo needs a second person (planner/trust.py).

-- One entry for each thing that moved a Muxxy dev's trust: a decision on a change of theirs that waited for review,
-- a change that was reverted, a mark taken off, and a record started over. Only a sysadmin and the services read it
-- (row_rules.py).
CREATE TABLE IF NOT EXISTS planner.trust_record (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    -- The dev's email, in lower case.
    dev text NOT NULL,
    -- approved, sent_back, withdrawn, reverted, mark_removed or started_over.
    outcome text NOT NULL,
    -- The task and the pull request the entry is about; NULL for a record started over.
    task_id text,
    change text,
    -- Why the change waited: new_dev, not_trusted, spot_check, protected_file, sysadmin_goal, unknown_author or outside_push; NULL
    -- when none.
    why text,
    -- What happened, as a sentence for the sysadmin.
    reason text NOT NULL DEFAULT '',
    decided_by text NOT NULL,
    -- Whether the sysadmin approved it with YOLO.
    yolo boolean NOT NULL DEFAULT false,
    at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS trust_record_dev ON planner.trust_record (dev, id);
CREATE INDEX IF NOT EXISTS trust_record_task ON planner.trust_record (task_id);

-- The secret the spot checks are drawn with. Muxxy's repo is public, so without it a dev could work out from a task's
-- id whether it will be checked. Only the services read it.
CREATE TABLE IF NOT EXISTS planner.trust_secret (
    only_one boolean PRIMARY KEY DEFAULT true CHECK (only_one),
    secret text NOT NULL
);
INSERT INTO planner.trust_secret (secret)
    VALUES (replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', ''))
    ON CONFLICT (only_one) DO NOTHING;

-- Each pull request a Muxxy dev's goal merged on Muxxy's own repo, with a fingerprint of the lines each file gained
-- and lost, so a later merge that undoes one is known. A change to docs alone deploys nothing and has no row.
-- reviewed_by: who approved it, NULL for one that merged with no second person.
CREATE TABLE IF NOT EXISTS planner.muxxy_change (
    change text PRIMARY KEY,
    task_id text NOT NULL,
    dev text NOT NULL,
    files jsonb NOT NULL DEFAULT '[]'::jsonb,
    reviewed_by text,
    merged_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS muxxy_change_dev ON planner.muxxy_change (dev, merged_at);

-- Who wrote each issue Muxxy has read or filed and everyone who changed its words, sysadmins left out
-- (planner/muxxy_devs.py). An issue with no row is one whose authors Muxxy never kept.
CREATE TABLE IF NOT EXISTS planner.issue_authors (
    ref text PRIMARY KEY,
    authors text[] NOT NULL DEFAULT '{}',
    -- The issues still to be read before every author is known: ones it was written from whose tracker did not answer,
    -- or itself. Empty once all are.
    unread text[] NOT NULL DEFAULT '{}',
    kept_at timestamptz NOT NULL DEFAULT now()
);
-- The issues Muxxy filed before it kept their authors: the goal's owner when that is a Muxxy dev, else nobody but
-- Muxxy.
INSERT INTO planner.issue_authors (ref, authors)
    SELECT f.ref, COALESCE(array_agg(DISTINCT lower(COALESCE(g.owner, g.created_by)))
        FILTER (WHERE u.email IS NOT NULL), '{}')
    FROM planner.filing f
    LEFT JOIN planner.goal g ON g.id = f.goal_id
    LEFT JOIN planner.console_user u
        ON lower(u.email) = lower(COALESCE(g.owner, g.created_by)) AND u.muxxy_dev AND u.role <> 'admin'
    WHERE f.ref IS NOT NULL
    GROUP BY f.ref
    ON CONFLICT (ref) DO NOTHING;
