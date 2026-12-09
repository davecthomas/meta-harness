-- Work only a person can do (docs/technical-design.md, "Creating a goal"): where the step its hold names is done, in the shapes
-- System health's setup cards use (problems.FIX_AT). Null for every other hold.
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS held_fix_at text;
