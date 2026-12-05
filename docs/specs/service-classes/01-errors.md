# 1. Errors

## Problem
63 error classes and 305 `HTTPException` raises in 36 files each pick their own status and wording. Activities
raise `ApplicationError` with a type string at about 70 sites. Each log call decides by itself whether to mark a
problem for Muxxy Health.

## Scope
The error classes in `src/meta_harness`, and how one becomes an API answer, an activity failure and a log line. Out
of scope: the wording rules of `said.py`; moving routes off `HTTPException`, which is spec 11.

## Pattern
A small class hierarchy with a translator at each edge. The kinds differ by who can fix the error.

## Interface
- `MuxxyError(what, do)`, with kinds `YoursToFix`, `SettingError`, `OutsideError` (names the system, says whether
  a retry may work) and `Fault`. Features subclass a kind; each class carries its status.
- The API translator replaces `said.install_scrubber`. The body keeps `detail` and adds fields, so old and new
  code read it during a deploy.
- The activity translator maps a class to `ApplicationError`. Existing type strings are kept: recorded histories
  and retry policies read them.
- Logging an error marks its problem kind from its class.

## Depends on
Nothing.

## Done when
Every error class derives from a kind and both translators are installed in every service. The ratchet's list of
classes not yet moved is empty.
