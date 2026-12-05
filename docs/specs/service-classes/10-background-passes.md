# 10. Background passes

## Problem
About seven repeating passes are started by hand in service lifespans, and 11 one-shot tasks are started in routes
with nobody watching them. Each catches its own failures. A pass that fails every time looks the same as one with
nothing to do, which hid the missing Muxxy Health summaries for a day.

## Scope
Repeating passes and one-shot background tasks in the planner, the task service, the scheduler, the event service
and costs. Out of scope: Temporal workflows and activities; loops that page, retry or heartbeat.

## Pattern
A registered job runner. Every pass has the same life (start, time, catch, record, wait) and only its body differs.

## Interface
- `passes.register(name, every, body)` and `passes.once(name, body)`.
- The runner runs as `Work.for_deployment(name)`. A body that works for a goal makes `Work.for_goal` per item.
- Each run is recorded: when, how long, and its error if it failed.
- `passes.status(name)` gives a page when the pass last ran and why it last failed. A pass that keeps failing is
  one problem in Muxxy Health.

## Depends on
Errors, settings, work context, database.

## Done when
Every background task a service starts goes through the runner. A check fails `asyncio.create_task` in service
code outside it.
