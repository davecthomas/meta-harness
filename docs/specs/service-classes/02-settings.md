# 2. Settings

## Problem
The environment is read 120 times in 56 files. A setting's name, type and default are repeated where it is read, so
startup cannot check them all and two readers can disagree on a default.

## Scope
Muxxy's own environment variables. Out of scope: config kinds and per-user overrides, which change at runtime and
keep their stores; passing the environment to a child process.

## Pattern
One typed, declared settings object per service. A setting is data, so one declaration serves every reader.

## Interface
- `settings.load(service)` returns an object with one typed field per setting. Tests call it again after changing
  the environment.
- Each field declares what a bad value does: fall back and report (`fallback.py`), or stop the service.
- Code receives the object or the field it needs.

## Depends on
Errors.

## Done when
No file outside the settings module reads a Muxxy setting from the environment. The ratchet's list is empty.
