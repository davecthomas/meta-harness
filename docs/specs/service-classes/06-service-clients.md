# 6. Calls between Muxxy's services

## Problem
`TaskClient`, `GoalsClient` and `EventClient` exist, yet the planner's address is read in 26 places and the task
service's in 7. Callers build requests to sibling services by hand and pass identity in headers they set
themselves. `Events` is declared again as a small interface in 4 files.

## Scope
Every call from one Muxxy service to another, and the edge's calls to them. Out of scope: the services' own routes.

## Pattern
Thin typed clients, one per service, built by the HTTP factory. One client per service is the whole design; the
work is moving callers onto them.

## Interface
- `clients.tasks(work)`, `clients.planner(work)`, `clients.events(work)`, `clients.scheduler(work)`.
- Each method is one route, typed in and out. The client sends `Work` in the headers the receiving service reads.
- One `Events` interface, in `events/client.py`.

## Depends on
Errors, settings, work context, outbound HTTP.

## Done when
No file outside the clients names a sibling service's address or path, and a check fails one that does.
