# 1. Errors

## Problem
Muxxy has 50 error classes and 305 `HTTPException` raises in 36 files. Each picks its own status code and wording.
226 log calls decide one by one whether to mark a problem for Muxxy Health. A person reads whatever that one author
wrote.

## Scope
Every error raised in `src/meta_harness`, how it becomes an API answer, how it is logged, and how the console shows
it. Out of scope: the wording rules of `said.py`, which stay.

## Pattern
A small class hierarchy with one translator at the API edge. The kinds differ by who can fix the error, which is
what subclasses express.

## Interface
- `MuxxyError(what, do)` as the base, with four kinds: `YoursToFix` (the user's input), `SettingError` (an admin's
  setting), `OutsideError` (another system, with its name and whether a retry may work), `Fault` (Muxxy's own).
- One exception handler maps kind to status and body. Routes raise errors and never an `HTTPException`.
- Logging an error marks its problem kind from its class.
- The console draws every error body through `ErrorAlert`.

## Depends on
Nothing.

## Done when
No file outside the errors module raises `HTTPException` or defines an error class that is not one of the four
kinds, and a check fails one that does.
