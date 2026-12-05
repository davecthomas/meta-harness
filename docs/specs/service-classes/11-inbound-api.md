# 11. Inbound API

## Problem
200 routes in 40 files. Identity is read in one middleware per service. Authorization and failure are per route:
27 inline admin checks, `admin` and `operator` dependencies defined again in each service, and 305
`HTTPException` raises.

## Scope
Every route of the planner, the task service, the event service, the scheduler and the edge. Out of scope: paths
and payloads, which stay.

## Pattern
One middleware and shared dependencies. A per-route step can be forgotten; a middleware cannot.

## Interface
- One middleware, shared by the services, builds `Work` from the request and runs the route inside it.
- `needs(admin)` and `needs(operator)` are the authorization dependencies.
- A route returns data or raises a `MuxxyError`. `found(row, what)` raises the standard not-found.

## Depends on
Errors, work context.

## Done when
No route module reads identity headers, checks a role inline or raises `HTTPException`. The ratchet's list is
empty.
