# 7. Spend

## Problem
Costs are written to 4 tables from 6 places. Each feature has its own limit code, and 9 of the 12 places that call
a model have none. Cost reports are added up from different sources and can disagree.

## Scope
Recording what Muxxy spends on models and deciding whether a call may be made. Out of scope: prices, which the
gateway reports, and the Performance pages that read the totals.

## Pattern
An append-only ledger and a chain of limit rules. Limits stack (goal, user, feature, month) and any one can say no.

## Interface
- `spend.allow(work, purpose, expected_usd)` returns yes, or a `SettingError` that names the limit reached and
  where to raise it.
- `spend.record(work, purpose, usd, detail)` writes one row.
- A limit is a rule registered once, with its scope and its setting.
- Totals by goal, day, user and feature are views over the ledger.

## Depends on
Errors, settings, work context, database.

## Done when
One table holds new spend, the 4 old tables are read only for history, and no feature holds limit code.
