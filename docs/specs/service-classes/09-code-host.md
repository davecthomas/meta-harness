# 9. Code host

## Problem
`run_service/code_host.py` does most GitHub work, and 3 other files call GitHub's API as well. `CodeHost` and
`Host` are separate interfaces in 2 files. Whose access a write uses is a hidden value that defaults to the GitHub
App.

## Scope
Every read and write to a code host: repos, branches, pull requests, checks, merges, workflow files. Out of scope:
issue trackers, which have their interface.

## Pattern
An interface with an adapter, as `trackers/base.py` has. That design is proven here and leaves room for a second
host.

## Interface
- `CodeHost`, with methods grouped as repos, pull requests, checks and merges, each taking `Work`.
- `GitHub` as its one adapter, built on the HTTP factory, choosing the App's or a person's access from
  `work.acts_as`.
- The rule that only the control plane writes to a code host is held here.

## Depends on
Errors, settings, work context, outbound HTTP.

## Done when
No file outside the adapter calls GitHub's API, one `CodeHost` interface remains, and a check fails a second.
