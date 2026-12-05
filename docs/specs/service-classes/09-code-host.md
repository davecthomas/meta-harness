# 9. Code host

## Problem
`run_service/code_host.py` is a module of functions imported by 17 files across four services. Whose access a call
uses is a hidden value that defaults to the GitHub App, and the GitHub tracker reads it too.

## Scope
Reads and writes to a code host: repos, branches, pull requests, checks, merges, workflow files; and identity in
the trackers. Out of scope: the token modules (`github_app.py`, `github_user.py`), GitHub's status page, the
tracker's issue calls.

## Pattern
An interface with an adapter, as `trackers/base.py` has.

## Interface
- `CodeHost`, grouped as repos, pull requests, checks and merges, each method taking `Work`.
- `GitHub` as its adapter, outside `run_service`, built on the HTTP factory, choosing the App's or a person's
  access from `work.acts_as`.
- `Tracker.bound` takes `Work`.
- Text helpers that call no host (`acceptance_checks`, `issue_paths`) move out.

## Depends on
Errors, settings, work context, outbound HTTP.

## Done when
GitHub's API is called only from the adapter, the GitHub tracker and the two token modules, and `acting._acting`
has no reader. The ratchet's list is empty.
