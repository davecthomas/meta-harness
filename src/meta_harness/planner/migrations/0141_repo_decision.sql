-- What people decided about a repo in Agent Chat (planner/decisions.py, docs/specs/repo-decisions.md). Each decision
-- has one rule for the repo's root rules file, kept in planner.repo_rule with origin `decision`: the rule's status
-- says where it is. A decision that another replaced stays here and names the one that replaced it.
CREATE TABLE IF NOT EXISTS planner.repo_decision (
    id text PRIMARY KEY,
    -- The save it came from: the draft's ID. The same save sent twice makes one decision.
    key text NOT NULL,
    repo text NOT NULL,
    title text NOT NULL CHECK (length(title) BETWEEN 1 AND 80),
    stands text NOT NULL CHECK (length(stands) BETWEEN 1 AND 600),
    why text NOT NULL CHECK (length(why) BETWEEN 1 AND 300),
    rule_id bigint NOT NULL REFERENCES planner.repo_rule (id),
    -- The heading of the file the rule goes under. Empty when the file has none that fits.
    heading text NOT NULL DEFAULT '',
    -- The lines of the file the rule takes the place of.
    lines text[] NOT NULL DEFAULT '{}',
    replaced_by text REFERENCES planner.repo_decision (id),
    decided_by text NOT NULL,
    decided_at timestamptz NOT NULL DEFAULT now(),
    -- The post in the person's own room it was made from. Only they are given it.
    post text NOT NULL DEFAULT '',
    -- The model call that wrote it (call_provenance.py).
    made_by jsonb NOT NULL DEFAULT '{}',
    UNIQUE (decided_by, key)
);
CREATE INDEX IF NOT EXISTS repo_decision_repo ON planner.repo_decision (repo, decided_at);
CREATE INDEX IF NOT EXISTS repo_decision_rule ON planner.repo_decision (rule_id);

-- The name of the root rules file the newest coding run read: AGENTS.md or CLAUDE.md. Empty when the repo has none, or
-- when no run has read it since this column was added.
ALTER TABLE planner.repo_guidance ADD COLUMN IF NOT EXISTS path text NOT NULL DEFAULT '';
