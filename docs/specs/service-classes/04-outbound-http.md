# 4. Outbound HTTP

## Problem
37 HTTP clients are built in 34 files. Retries are shared through `retrying.py`. The timeout (8 values), the status
check, the `except httpx` (48 of them) and the error raised are each caller's own.

## Scope
Every call Muxxy makes over HTTP. Out of scope: the retry rules, which stay in `retrying.py`; the edge's streaming
proxy and the sandbox, which keep their own loops.

## Pattern
A client factory wrapping the retry transport. Timeout, retry and failure handling are the same for every service.
Address and credential differ per call (per installation, per connection, per run), so the layer above supplies
them.

## Interface
- `http.client(service, base_url, auth)` returns a client with that service's timeout and retry policy.
- A call returns parsed data or raises `OutsideError` naming the service. No caller reads a status code or catches
  an `httpx` error, except where a status is the answer (404 as "none").
- Outages are reported to `outside.py` from here.

## Depends on
Errors, settings.

## Done when
`httpx` clients are built in one module besides the two named exceptions. The ratchet's list is empty.
