-- Whether System health last gave the problem's issue its label (health/settings.py's LABEL), or filed or left it
-- without one (health/filing.py). The label changes only when what store.labeled decides for the problem changes,
-- so a label a person adds or takes off in the tracker stays as they left it. Null for an issue filed before the
-- label was fixed: the follow pass gives such an open issue the label once, unless its problem is held.
ALTER TABLE planner.health_problem ADD COLUMN IF NOT EXISTS issue_labeled boolean;
