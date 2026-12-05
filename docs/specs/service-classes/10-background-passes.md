# 10. Background passes

## Problem
45 hand-written loops run Muxxy's background work. 205 places catch every error and go on, and each decides by
itself whether to log it, mark it or show it. A pass that fails every time looks the same as one with nothing to
do, which hid the missing Muxxy Health summaries for a day.

## Scope
Every repeating piece of work in the planner, the task service, the scheduler and the Task Manager. Out of scope:
Temporal workflows, which have their own runner.

## Pattern
A registered job runner. Every pass has the same life (start, time, catch, record, wait) and only its body differs.

## Interface
- `passes.register(name, every, work, body)`.
- The runner records each run: when, how long, what it did, and its error if it failed.
- `passes.status(name)` gives the page that shows a pass's results when it last ran and why it last failed.
- A pass that fails repeatedly is one problem in Muxxy Health, named for the pass.

## Depends on
Errors, settings, work context, database.

## Done when
No `while True` loop or catch-all `except Exception` remains outside the runner in service code, and a check fails
a new one.
