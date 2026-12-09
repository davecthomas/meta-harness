-- The rules Muxxy learns about a repo from its work, and the repo's AGENTS.md as runs last saw it
-- (planner/lessons.py, docs/technical-design.md, "Repository guidance").
--
-- A rule starts as a candidate. Seen in 3 events across 2 tasks it becomes a rule, waiting for the next coding run
-- in its repo to add it to AGENTS.md (proposed, with that task). Once the repo's AGENTS.md says it, it is kept; a
-- rule the file no longer says is removed, and never goes to a run again.

CREATE TABLE IF NOT EXISTS planner.repo_rule (
    id bigserial PRIMARY KEY,
    repo text NOT NULL,
    text text NOT NULL,
    status text NOT NULL DEFAULT 'candidate'
        CHECK (status IN ('candidate', 'rule', 'proposed', 'kept', 'removed')),
    events integer NOT NULL DEFAULT 0,
    tasks text[] NOT NULL DEFAULT '{}',
    goal_id text,
    proposed_task text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (repo, text)
);

CREATE TABLE IF NOT EXISTS planner.repo_guidance (
    repo text PRIMARY KEY,
    -- The root AGENTS.md (or CLAUDE.md) the newest coding run read, at its base commit; empty when it had none.
    blob text NOT NULL DEFAULT '',
    text text NOT NULL DEFAULT '',
    seen_at timestamptz NOT NULL DEFAULT now(),
    -- The blob the last check of kept and proposed rules read, and when the repo's evidence was last learned from.
    checked_blob text,
    learned_at timestamptz
);
