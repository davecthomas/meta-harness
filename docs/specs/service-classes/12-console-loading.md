# 12. Console loading

## Problem
The console has one `call` for requests and one `ErrorAlert` for errors. Loading is each page's own: 290 effects
and 25 timers fetch, refresh and handle failure in their own way, so pages go stale or disagree after a change.

## Scope
How every page loads, refreshes and reloads data after an action. Out of scope: the pages' layout and the API.

## Pattern
One data hook. Loading, refreshing and failing are the same on every page.

## Interface
- `useData(key, load)` returns the data, whether it is loading, and its error.
- `changed(key)` reloads every page that shows that data, which replaces `reloadNeeds()` and the goal change signal.
- The event stream calls `changed` for the keys an event touches.

## Depends on
Inbound API (one error form).

## Done when
No page calls `setInterval` or fetches in its own effect, and a check fails one that does.
