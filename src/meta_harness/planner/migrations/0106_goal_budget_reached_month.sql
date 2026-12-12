-- The month, by its first day in UTC, goal_budget_reached was last recorded in, for a goal whose budget is per month
-- (it watches a label). The same budget reached in a later month is recorded again. Null for any other goal, which
-- records a budget once. Nullable, so old code runs beside it.
ALTER TABLE planner.goal ADD COLUMN IF NOT EXISTS budget_reached_month date;
