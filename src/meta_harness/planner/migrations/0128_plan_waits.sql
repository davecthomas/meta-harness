-- What a plan holds beside its questions (planner/plans.py), and the issues outside it that its tasks wait on
-- (planner/plan_waits.py). An older planner reads none of these columns.
-- The plan's points for after the release, one line each: they ask nobody anything. Null and empty: it has none.
ALTER TABLE planner.plan ADD COLUMN IF NOT EXISTS notes jsonb;
-- Where each issue outside the plan that a task of it waits on stood when Muxxy last looked, and when that was.
-- waits_at is null until Muxxy has looked at this version, and once its tasks changed since.
ALTER TABLE planner.plan ADD COLUMN IF NOT EXISTS waits jsonb;
ALTER TABLE planner.plan ADD COLUMN IF NOT EXISTS waits_at timestamptz;
-- The issues its tasks start without, by a person's choice: {"ref", "by", "at"} for each.
ALTER TABLE planner.plan ADD COLUMN IF NOT EXISTS starts_without jsonb;
-- The same choice on each issue the approved plan runs. The issue's own text may still name the wait on its
-- `Depends on:` line, so the sweep leaves these refs out of what its task waits on.
ALTER TABLE planner.issue_link ADD COLUMN IF NOT EXISTS starts_without text[] NOT NULL DEFAULT '{}';
