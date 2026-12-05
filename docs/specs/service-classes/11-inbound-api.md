# 11. Inbound API

## Problem
187 routes in 39 files. Sign-in is a shared dependency. Everything else is written per route: who the caller is
for the work below, what a failure answers, and how a missing record is said.

## Scope
Every route of the planner, the task service, the event service, the scheduler and the edge. Out of scope: the
routes' own paths and payloads, which stay.

## Pattern
Injected dependencies and the error translator. The framework already supports both, so no new structure is
needed.

## Interface
- A route declares `work: Work = Depends(work_of)` and receives who is asking.
- A route returns data or raises a `MuxxyError`. It builds no error answer.
- `found(row, what)` raises the standard not-found error for a missing record.

## Depends on
Errors, work context.

## Done when
No route reads identity from headers or raises `HTTPException`, and a check fails one that does.
