# 5. Database access

## Problem
`db.connect` is called 299 times in 70 files and a pool 90 times. Each query that returns users' rows adds its own
filter from the hidden "asking" value, so a query written without it returns everyone's rows.

## Scope
How a connection is opened, how a transaction is scoped, and how rows are limited to what a user may see. Out of
scope: the schema and migrations.

## Pattern
One connection helper and a scoped query helper that takes `Work`. The visibility rule is one rule and is written
once.

## Interface
- `db.session(work)` gives a connection for a piece of work.
- `session.visible(table)` returns the condition that limits that table to the rows `work` may see. A table with
  users' rows is declared as such once.
- The deployment's own work reads everything only through `Work.for_deployment`.

## Depends on
Errors, settings, work context.

## Done when
No query on a table with users' rows runs without the scoped helper, and a check over the source and the declared
tables fails one that does.
