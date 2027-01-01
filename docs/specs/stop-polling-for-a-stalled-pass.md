# Stop polling for Muxxy's own failures

## Why

Muxxy tells its pages and its passes of a change with an event. A few timers remain whose only job is to notice that a part of Muxxy failed. Each one reads on a pace and finds nothing.

**The screen watches for a stopped health pass.** Since pull request 2218 (Dec 31, 2026) the console reads `GET /v1/needs` every minute for each signed-in person, with the tab in view or not. Each of those reads builds the whole list, since the kept answer lasts one 60-second window (`needs.served`). A build takes 0.5 to 3 seconds. Issue VL-16884 is about that slow build, and was first seen on Dec 18, before this timer. The Health page and a goal with a health problem read on the same timer. The Overview reads `GET /v1/supervisor` every minute to notice a Task Manager that stopped.

The timer only shows one line sooner on a tab nobody touches. A stopped health pass is one that has not finished for 2 minutes (`decisions.STALL`). Every read and every action already works that out from the clock, and Muxxy starts no new work while the pass is late (`Record.current`).

**Nothing restarts a service that stays up and stops working.** systemd restarts a service that exits (`Restart=always`). Cloud Monitoring emails a sysadmin when the planner stops reporting (`deploy/terraform/platform/health.tf`). No unit sets a watchdog.

**A watch looks for a change that recorded no event.** Since pull request 1978 (Dec 22, 2026) the planner reads every goal, every open issue and every open task once per minute (`events/announced.py`). Production's event log holds no `change_found` event: the watch has found nothing. A test already fails a write that records no event (`tests/events/test_announced.py`), and each pass's own timer covers one that got through.

**The other timers cost little.** Production on Jan 1, 2027, 37 minutes after its services last started, on 16 cores with a load of 0.5: the planner used 8.5% of one core, the task service 6%, the event service 4%, the scheduler 1.5% and the worker under 1%. The scheduler's share includes admission every 3 seconds. This spec leaves those timers as they are.

## The rule

- Muxxy makes the change: an event says so.
- The change is outside Muxxy, or comes only with time: a timer, with its reason (`why`).
- A timer whose only job is to notice that a part of Muxxy failed: none. systemd restarts a service that is stuck. A pass that fails logs an error, and that error is an event.

## What to build

### systemd restarts a stuck service

A service tells systemd every 30 seconds that it still works. systemd ends a service that has said nothing for 120 seconds and starts it again. This is systemd's watchdog (`WatchdogSec`).

- `passes.py` sends the message: `WATCHDOG=1`, to the socket that `NOTIFY_SOCKET` names. It sends from a pass that runs in every copy of the service. The first message goes as the service starts.
- The message says one thing: the service's event loop turns. It reads no database, calls no other service and looks at no pass's result. A service whose database or tracker is down is alive, and a restart would not help it.
- With no `NOTIFY_SOCKET`, as in a test or on a laptop, it sends nothing and fails nothing.
- `environment.py` declares `NOTIFY_SOCKET`.
- The planner, the task service, the scheduler, the event service and the worker each start the pass.
- Their five unit files set `WatchdogSec=120`. `Restart=always` is already there.
- systemd takes the message from a unit's main process alone. A service that serves from a child process also sets `NotifyAccess=all`.
- The restart is a hard stop. The worker's activities start again on the next worker, as they do after a crash.

The sender ships before the unit files change. A deploy installs the new unit files while the old code still runs (`install_units` in `deploy/vm/services.sh`). Old code sends nothing, and systemd may then restart it every two minutes. A rollback installs the older release's own unit files.

### The screen stops watching for a stopped pass

Remove the minute timer from these reads. Each is then read again on its events alone:

- `GET /v1/needs`, in `console/src/features/overview/api.ts`. It keeps `always: true`.
- `GET /v1/sysadmin/health`, in `console/src/features/admin/api.ts`.
- `GET /v1/goals/{id}` for a goal with a health problem, in `console/src/features/goals/api.ts`.
- `GET /v1/supervisor`, in `console/src/features/tasks/api.ts`.

Delete `HEALTH_PACE`.

The console already covers the rest. A read that fails is tried again after 30 seconds (`READ_AGAIN_MS`). While the stream of changes is down, everything on screen is read every 15 seconds (`DOWN_MS`), and once more when the stream opens.

Update each place that describes these timers, in `docs/technical-design.md` and in the comments of the code and its tests.

### The watch for a change with no event goes

- Remove the `announced changes` pass from `planner/service.py`, and what it runs in `events/announced.py`: `check`, `watch`, `CHECK` and `EVERY_SECONDS`. Keep `FIELDS` and whatever `tests/events/test_announced.py` reads.
- Nothing records `change_found` after this. Its type stays registered, since a merged schema is never removed. Take it out of the `on` of the sweep and of the Task Manager, and write the signals table again (`uv run python -m meta_harness.signals`).
- Retire the scheduled check `planner`, `announced changes` (`scheduled.Check.retire`), so System health counts no missed run.
- The Health page's Events part loses its line for this watch (`WATCH` in `health/event_checks.py`, and the console's part).
- Update the design's Announced changes section and its Event service section, which describe the watch.

## Leave alone

- Every other timer. Most read something outside Muxxy or something that comes only with time, such as the needs watch, which finds an issue that nothing has moved for 15 minutes. A few read what Muxxy itself changes, such as admission, health changes and milestones. Those break the rule and stay, because they cost little. A new timer follows the rule.
- The events check. One event per minute for each service shows that events arrive.
- The timers of the Health page's Events part and of the health brief. They run only while that page is open.
- How `emit` sends. An event still in a service's memory when systemd ends the service is lost. That is rare, and each pass's own timer covers it.
- `GET /v1/needs` itself: how long a build takes (issue VL-16884), its kept answer with the 60-second window, and the check of a health ask's `valid_until`.
- `health/telemetry.py` and the Cloud Monitoring alerts. They tell a person. The restart reads none of the three ages: a planner whose database is down reports a late pass, and it is alive.
- The HTTP Gateway, Temporal, Postgres and the sandbox agent. The scheduler's server look already finds a server that stopped answering.
- Restarting a machine. This restarts a service.

## Build order

Four pull requests. The first three go in this order, each live on production before the next merges. The fourth needs none of the others.

### 1. The sender

Paths: `src/meta_harness/passes.py`, `src/meta_harness/environment.py`, `src/meta_harness/planner/service.py`, `src/meta_harness/tasks/service.py`, `src/meta_harness/scheduler/service.py`, `src/meta_harness/events/service.py`, `src/meta_harness/run_service/worker.py`, `docs/technical-design.md`

Checks:

- With a socket named in `NOTIFY_SOCKET`, the pass sends `WATCHDOG=1` to it.
- With none, it sends nothing and the pass does not fail.
- Each of the five services starts the pass, in every copy.
- No module but `environment.py` reads `NOTIFY_SOCKET`.

### 2. The unit files

Paths: `deploy/vm/units/mh-planner@.service`, `deploy/vm/units/mh-tasks@.service`, `deploy/vm/units/mh-scheduler@.service`, `deploy/vm/units/mh-events@.service`, `deploy/vm/units/mh-worker.service`, `tests/test_deploy.py`, `docs/technical-design.md`

Checks:

- Each of the five unit files sets `WatchdogSec=120` and `Restart=always`.
- No other unit file sets `WatchdogSec`.

### 3. The screen

Paths: `console/src/features/overview/api.ts`, `console/src/features/admin/api.ts`, `console/src/features/goals/api.ts`, `console/src/features/tasks/api.ts`, `tests/planner/test_needs.py`, `docs/technical-design.md`

Checks:

- The read of `GET /v1/needs` has no pace, and the test that fails one is back in `tests/planner/test_needs.py`.
- The reads of the Health page, of a goal with a health problem and of `GET /v1/supervisor` have no pace.
- `HEALTH_PACE` is gone from the console's source.
- The health brief and the Health page's Events part keep their timers.

### 4. The watch

Paths: `src/meta_harness/events/announced.py`, `src/meta_harness/planner/service.py`, `src/meta_harness/health/event_checks.py`, `console/src/features/admin`, `tests/events/test_announced.py`, `docs/technical-design.md`

Checks:

- The planner starts no pass named `announced changes`, and no code records `change_found`.
- `tests/events/test_announced.py` still fails a write of a declared field that records no event.
- The scheduled check `planner`, `announced changes` is retired.
- The signals table in `docs/technical-design.md` is up to date (`tests/test_signals.py`).
- The Health page's Events part shows no line for the watch.

## After the unit files deploy

A sysadmin checks this once on production. No test can.

- Stop the scheduler's process without ending it: `sudo systemctl kill -s STOP 'mh-scheduler@*'`. Within three minutes systemd ends it and starts it again, and `journalctl -u 'mh-scheduler@*'` says the watchdog did.
- A day later, `journalctl --since -1d | grep -i watchdog` shows no other restart.
