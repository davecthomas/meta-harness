# 6. Calls between Muxxy's services

## Problem
`TaskClient`, `GoalsClient` and `EventClient` exist. Other callers still build requests to a sibling service by
hand with `MH_SERVICE_KEY` (four in `run_service/activities.py`), and `Events` is declared again as a small
interface in 4 files.

## Scope
Every call from one Muxxy service to another. Out of scope: the edge's route table, a proxy that must name sibling
paths.

## Pattern
Thin typed clients, one per service, built by the HTTP factory.

## Interface
- `clients.tasks(work)`, `clients.planner(work)`, `clients.events(work)`.
- Each method is one route, typed in and out. The client sends `Work` in the headers the receiver reads.
- One `Events` interface, in `events/client.py`.

## Depends on
Errors, settings, work context, outbound HTTP.

## Done when
No file outside the clients and the edge's route table uses the service key or a sibling's path. The ratchet's
list is empty.
