# 4. Outbound HTTP

## Problem
37 HTTP clients are built in 34 files. Retries are shared through `retrying.py`. The address, the credential, the
timeout (8 different values), the status check (58 of them) and the error raised (45 `except httpx`) are each
caller's own.

## Scope
Every call Muxxy makes to another system or to one of its own services. Out of scope: the retry rules themselves,
which stay in `retrying.py`.

## Pattern
A client factory keyed by service name, wrapping the retry transport. What differs between services is data, so it
lives in one table.

## Interface
- `http.client(service)` returns a client with that service's address, credential, timeout and retry policy, read
  from settings.
- A call returns parsed data, or raises `OutsideError` naming the service. No caller reads a status code or catches
  an `httpx` error.
- Outages are reported to `outside.py` from here.

## Depends on
Errors, settings.

## Done when
`httpx.Client` and `httpx.AsyncClient` are built in one module, and a check fails any other.
