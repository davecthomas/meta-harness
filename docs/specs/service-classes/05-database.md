# 5. Database access

## Problem
`db.connect` is called 299 times in 70 files. The rule for which goals a user may see is in one place
(`owners.py`), and a query uses it only if its author remembered. With nobody asking, it returns every row.

## Scope
How a connection is opened and how users' rows are limited. Out of scope: the schema, and queries on tables with
no users' rows.

## Pattern
Row-level security in Postgres, set by one session helper. The database enforces the rule, so no query can skip
it. If a measured cost rules that out, the fallback is a store-module rule: only store modules name a users'
table, and each read takes `Work`.

## Interface
- `db.session(work)` opens a connection and sets who is asking for that session.
- A policy on each users' table limits rows to what that user may see. Migrations only add.
- `Work.for_deployment` is the one way to read everything.

## Depends on
Errors, settings, work context.

## Done when
Every users' table has its policy and every connection comes from `db.session`. The ratchet's list of
`db.connect` callers is empty and `owners._asking` has no reader.
