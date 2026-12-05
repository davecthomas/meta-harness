# 7. Spend

## Problem
Model cost is already recorded as events and harvested into `costs.daily_cost`. Limits are separate: each feature
that has one keeps its own running total (`planner.health_spend`, `planner.narrative_spend`) and its own check,
and 9 of the 12 places that call a model have none.

## Scope
Deciding whether a direct model call may be made, and recording what it cost. Out of scope: task and goal budgets
and a run's grant, which the run service and the gateway enforce; prices; cost reports.

## Pattern
A chain of limit rules over running totals. Limits stack (user, feature, month) and any one can say no.

## Interface
- `spend.allow(work, purpose)` checks the totals so far and returns yes, or a `SettingError` naming the limit
  reached and where to raise it.
- `spend.record(work, purpose, usd)` emits one cost event, which `costs` harvests, and updates the totals.
- A limit is a rule registered once with its scope and setting.
- Totals include the two old tables until their windows pass.

## Depends on
Errors, settings, work context, database.

## Done when
No feature holds a limit check or a spend table of its own. The ratchet's list is empty.
