# 2. Settings

## Problem
The environment is read 120 times in 56 files. A setting's name, type and default are repeated where it is read, so
startup cannot check them all, and two readers can disagree on a default.

## Scope
Every environment variable and every config kind a service reads. Out of scope: the config kinds' own documents and
their console pages.

## Pattern
One typed settings object for each service, built once at startup. A setting is data with a name, a type and a
default, so one declaration serves every reader.

## Interface
- `settings.load(service)` returns a frozen object with one typed field per setting.
- Each field declares what a bad value does: fall back and report (`fallback.py`), or stop the service.
- Code receives the object, or the one field it needs, as an argument.

## Depends on
Errors (a bad setting is a `SettingError`).

## Done when
`os.environ` is read in one module, and a check fails a read anywhere else.
