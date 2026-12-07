-- Deploys disrupt no work (docs/specs/deploys-disrupt-no-work.md).
--
-- An approval a planner restart cut short is carried on by the next planner, as the person who approved it and
-- with the tracker they chose.
ALTER TABLE goal ADD COLUMN IF NOT EXISTS approving_by text;
ALTER TABLE goal ADD COLUMN IF NOT EXISTS approving_track boolean;
-- The plan version approved: a planner carries on only that one, never one made since.
ALTER TABLE goal ADD COLUMN IF NOT EXISTS approving_version integer;

-- Each issue Muxxy files, by a key that names what it files, recorded before the tracker is asked
-- (planner/filings.py). A try cut between the tracker's answer and the record looks for the key's mark among the
-- repo's open issues before it files.
CREATE TABLE IF NOT EXISTS planner.filing (
    key text PRIMARY KEY,
    repo text NOT NULL,
    goal_id text,
    ref text,
    started_at timestamptz NOT NULL DEFAULT now(),
    filed_at timestamptz
);
