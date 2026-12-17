-- The message of a sighting with its numbers folded to "#" and its words kept (health/store.py, shape), written at
-- ingest: the week's shapes and their counts tell the check which pages, routes or files a problem's line logged
-- (health/assess.py). Null for a sighting read before this column.
ALTER TABLE planner.health_sighting ADD COLUMN IF NOT EXISTS shape text;
-- What the check of a problem found (health/assess.py): its verdict, what the line reports, why, the code it cites,
-- the issue it drafted for a bug, its model and cost, when, the week's count then, the digests of the files it read,
-- and the issue close it was made for. Kept so a retry or a later pass pays for no second check. Null until checked.
ALTER TABLE planner.health_problem ADD COLUMN IF NOT EXISTS assessment jsonb;
-- When the last check of the problem failed: no check is tried again for it for a day (health/assess.py).
ALTER TABLE planner.health_problem ADD COLUMN IF NOT EXISTS check_failed_at timestamptz;
-- What an approved plan of the Self-healing system goal said when it left the problem's issue out: its reason, the
-- goal and when (planner/planning.py). The Health page shows it, and the problem's next check reads it.
ALTER TABLE planner.health_problem ADD COLUMN IF NOT EXISTS plan_left_out jsonb;
