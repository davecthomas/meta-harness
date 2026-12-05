# 12. Console loading

## Problem
The console has one `call` for requests and one `ErrorAlert` for errors. Loading is each page's own: effects and
timers fetch, refresh and handle failure in their own way, so pages go stale or disagree after a change.

## Scope
How a page loads, refreshes and reloads data after an action. Out of scope: layout, the API, and timers that only
draw a clock.

## Pattern
A query cache with invalidation by key: TanStack Query, unless its size or a conflict with the event stream rules
it out, in which case one hook with the same two calls.

## Interface
- `useData(key, load)` returns the data, whether it is loading, and its error.
- `changed(key)` reloads every page showing that data. `reloadNeeds()` becomes `changed("needs")`, and AGENTS.md
  and `test_needs.py` change in the same pull request.
- The event stream calls `changed` for the keys an event touches.

## Depends on
Inbound API.

## Done when
No page calls the API inside its own effect or polls with a timer. The ratchet's list is empty.
