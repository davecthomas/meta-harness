# Stop polling for Muxxy's own failures

## Why

Muxxy tells its pages and its passes of a change with an event. A few timers remain whose only job is to notice that a part of Muxxy failed. Each one reads on a pace and finds nothing.

**The screen watches for a stopped health pass.** Since pull request 2218 (Dec 31, 2026) the console reads `GET /v1/needs` every minute for each signed-in person, with the tab in view or not. Each of those reads builds the whole list, since the kept answer lasts one 60-second window (`needs.served`). A build takes 0.5 to 3 seconds. Issue VL-16884 is about that slow build, and was first seen on Dec 18, before this timer. The Health page and a goal with a health problem read on the same timer.

The timer only shows one line sooner on a tab nobody touches. A stopped health pass is one that has not finished for 2 minutes (`decisions.STALL`). Every read and every action already works that out from the clock, and Muxxy starts no new work while the pass is late (`Record.current`). Cloud Monitoring emails a sysadmin when the pass has not finished in two minutes (`deploy/terraform/platform/health.tf`).

**Nothing restarts a service that stays up and stops working.** systemd restarts a service that exits (`Restart=always`). Cloud Monitoring emails a sysadmin when the planner stops reporting. No unit sets a watchdog.

**A watch looks for a change that recorded no event.** Since pull request 1978 (Dec 22, 2026) the planner reads every goal, every open issue and every open task once per minute (`events/announced.py`). Production's event log holds no `change_found` event: the watch has found nothing. A test fails a writer of those fields that the table does not name (`tests/events/test_announced.py`). If a named writer sent no event, a pass would find the change on its own timer, and a page would show the old row until its next event.

**The other timers cost little.** Production on Jan 1, 2027, 37 minutes after its services last started, on 16 cores with a load of 0.5: the planner used 8.5% of one core, the task service 6%, the event service 4%, the scheduler 1.5% and the worker under 1%. The scheduler's share includes admission every 3 seconds. This spec leaves those timers as they are.

## The rule

- Muxxy makes the change: an event says so.
- The change is outside Muxxy, or comes only with time: a timer, with its reason (`why`).
- A part of Muxxy that fails is found by what watches it from outside: systemd for a service whose event loop stopped, Cloud Monitoring for a health pass that stopped finishing, the events check for events that stopped arriving. No page reads on a timer to find one, and no pass reads the database for a change another part did not say.

## What to build

### systemd restarts a stuck service

A service tells systemd every 30 seconds that its event loop still turns. systemd ends a service that has said nothing for five minutes and starts it again. This is systemd's watchdog (`WatchdogSec`).

- A new module, `src/meta_harness/watchdog.py`, holds the pass. Each turn sends `WATCHDOG=1` to the socket that `NOTIFY_SOCKET` names. It sends on the event loop, never in a thread, so a full thread pool cannot stop the message.
- The message says one thing: the event loop turns. It reads no database, calls no other service and looks at no pass's result. A service whose database or tracker is down is alive, and a restart would not help it.
- So a pass stuck in a thread, as on a database lock, brings no restart: the loop still turns. The Cloud Monitoring email covers a health pass that stops finishing.
- With no `NOTIFY_SOCKET`, as in a test, on a laptop or under a unit with no watchdog, no pass starts.
- `environment.py` declares `NOTIFY_SOCKET`.
- Two places start the pass. `cli._served` starts it before the app's own startup, for every service that `mh <service> serve` runs. `worker.main` starts it for the worker. The first message goes as the event loop starts.
- With a socket, the module also turns on Python's `faulthandler`. systemd ends a stuck service with SIGABRT, and the journal then shows where each thread was.
- Five unit files set `WatchdogSec=300`: the planner, the task service, the scheduler, the event service and the worker. `Restart=always` is already there. The limit is five minutes because nothing measures how long a healthy service's event loop can block, and a restart that comes three minutes later loses nothing.
- The sandbox agent is served through `cli._served` too. Its unit sets no watchdog, so it gets no socket and sends nothing.
- The restart is a hard stop, as a crash is. The worker's activities start again on the next worker, and each spends one try.

The sender and the unit files go in one pull request. A running service gets the watchdog and its socket at its next start, never from `daemon-reload` (checked on systemd 252, which production runs). A deploy installs the new units, then points at the new code, then starts each service again, so each starts under its new unit with its new code. A service that crashes in the seconds between runs the old code under the new unit until the deploy replaces it. A rollback installs the older units again (`deploy/vm/services.sh`).

### The screen stops watching for a stopped pass

Remove the minute timer from these reads. Each is then read again on its events alone:

- `GET /v1/needs`, in `console/src/features/overview/api.ts`. It keeps `always: true`.
- `GET /v1/sysadmin/health`, in `console/src/features/admin/api.ts`.
- `GET /v1/goals/{id}`, in `console/src/features/goals/api.ts`. It loses its `health` kind too. Most health events name no goal, so with that kind each one reads every goal in view again. The card of the problem a goal fixes then updates with the goal's own changes, and when the page or the stream of changes opens.

Delete `HEALTH_PACE`.

The console already covers the rest. A read that fails is tried again after 30 seconds (`READ_AGAIN_MS`). While the stream of changes is down, everything on screen is read every 15 seconds (`DOWN_MS`), and once more when the stream opens.

Update the tests that wait for the timer, and the comments that describe it.

### The watch for a change with no event goes

- Remove the `announced changes` pass from `planner/service.py`, and what it runs in `events/announced.py`: `check` and `watch`, with the reads only they call (`planner/store.py`, `tasks/store.py`) and their test, `tests/events/test_announced_watch.py`. Keep `FIELDS`, `CHECK` and whatever `tests/events/test_announced.py` reads.
- Nothing records `change_found` after this. Its type stays registered, since a merged schema is never removed. Take it out of the `on` of the sweep and of the Task Manager (`planner/service.py`, `supervisor/loop.py`) and out of `signals.py`, and write the signals table again (`uv run python -m meta_harness.signals`).
- Retire the scheduled check `planner`, `announced changes`, so System health counts no missed run: the planner calls `announced.CHECK.retire()` each time it takes the lead (`take_over` in `planner/service.py`). It runs there, and never at startup. During a deploy the old planner still leads and still runs the pass, and a pass that starts puts the check back (`Check.start`).
- The Health page's Events part loses its line for this watch: the `changes` line of `event_checks.read`, and the console's part. The constants `WATCH` and `CHANGES` stay in `health/event_checks.py`, since the past runs are still read by them.
- Update the design's Announced changes section and its Event service section, which describe the watch.

## Leave alone

- Every other timer. Most read something outside Muxxy or something that comes only with time, such as the needs watch, which finds an issue that nothing has moved for 15 minutes. A few read what Muxxy itself changes, such as admission, health changes and milestones. Those break the rule and stay, because they cost little. A new timer follows the rule.
- The events check. One event per minute for each service shows that events arrive.
- The Overview's read of `GET /v1/supervisor` every minute. Its warning that the Task Manager is late comes from the clock, and no event says the Task Manager caught up. Without the timer the warning would stay on screen after it stopped being true.
- The timers of the Health page's Events part and of the health brief. They run only while that page is open.
- How `emit` sends. An event still in a service's memory when systemd ends the service is lost. That is rare, and each pass's own timer covers it.
- `GET /v1/needs` itself: how long a build takes (issue VL-16884), its kept answer with the 60-second window, and the check of a health ask's `valid_until`.
- `health/telemetry.py` and the Cloud Monitoring alerts. They tell a person. The restart reads none of the three ages: a planner whose database is down reports a late pass, and it is alive.
- A limit on how long a pass's turn may take. A pass stuck in a thread is rare, and a limit would restart a service whose database is slow.
- The HTTP Gateway, Temporal, Postgres and the sandbox agent. The scheduler's server look already finds a server that stopped answering.
- Restarting a machine. This restarts a service.

## Build order

Three pull requests, merged one at a time. The restart goes first. The watch needs neither of the others and merges next. The screen merges once the restart is live on production and its check there has passed, so nothing that shows a stuck service goes before the restart is there.

### 1. The restart

Paths: `src/meta_harness/watchdog.py`, `src/meta_harness/environment.py`, `src/meta_harness/cli.py`, `src/meta_harness/run_service/worker.py`, `deploy/vm/units/mh-planner@.service`, `deploy/vm/units/mh-tasks@.service`, `deploy/vm/units/mh-scheduler@.service`, `deploy/vm/units/mh-events@.service`, `deploy/vm/units/mh-worker.service`, `tests/test_watchdog.py`, `tests/test_deploy.py`, `docs/technical-design.md`

Checks:

- With a socket named in `NOTIFY_SOCKET`, a turn sends `WATCHDOG=1` to it.
- With none, no pass starts and nothing fails.
- A service served through `cli._served` starts the pass before its own startup, and `worker.main` starts it.
- No module but `environment.py` reads `NOTIFY_SOCKET`.
- Each of the five unit files sets `WatchdogSec=300` and `Restart=always`, and no other unit file sets `WatchdogSec`.
- The signals table in `docs/technical-design.md` is up to date (`tests/test_signals.py`).

### 2. The watch

Paths: `src/meta_harness/events/announced.py`, `src/meta_harness/planner/service.py`, `src/meta_harness/planner/store.py`, `src/meta_harness/tasks/store.py`, `src/meta_harness/supervisor/loop.py`, `src/meta_harness/signals.py`, `src/meta_harness/health/event_checks.py`, `console/src/features/admin`, `tests/events`, `tests/planner/test_woken_goals.py`, `tests/planner/test_health_events.py`, `tests/supervisor/test_event_finds_stopped_task.py`, `docs/technical-design.md`

Checks:

- The planner starts no pass named `announced changes`, and no code records `change_found`.
- `tests/events/test_announced.py` still fails a write of a declared field that records no event.
- A planner that takes the lead retires the scheduled check `planner`, `announced changes`: `scheduled.coverage` holds no such row and `scheduled.retired` names it.
- The signals table in `docs/technical-design.md` is up to date (`tests/test_signals.py`).
- The Health page's Events part shows no line for the watch.

### 3. The screen

Paths: `console/src/features/overview/api.ts`, `console/src/features/overview/needsYou.test.ts`, `console/src/features/admin/api.ts`, `console/src/features/admin/HealthPage.test.tsx`, `console/src/features/goals/api.ts`, `tests/planner/test_needs.py`

Checks:

- The read of `GET /v1/needs` has no pace, and the test that fails one is back in `tests/planner/test_needs.py`.
- The reads of the Health page and of a goal have no pace, and the read of a goal has no `health` kind.
- `HEALTH_PACE` is gone from the console's source.
- The health brief, the Health page's Events part and `GET /v1/supervisor` keep their timers.

## After the restart deploys

A sysadmin checks this on production. No test can.

- Five minutes after the deploy, each of the five services shows a limit of five minutes, a last message under a minute old and no restart: `systemctl show 'mh-planner@*' 'mh-tasks@*' 'mh-scheduler@*' 'mh-events@*' mh-worker -p Id -p WatchdogUSec -p WatchdogTimestamp -p NRestarts`.
- A day later, `journalctl --since -1d | grep "Watchdog timeout"` shows nothing.
- If systemd restarts a healthy service, `sudo systemctl service-watchdogs no` turns every watchdog off at once. Then revert the pull request.
- To see one restart happen, stop the scheduler's process without ending it: `sudo systemctl kill -s STOP 'mh-scheduler@*'`. Admission waits while it is stopped. Within six minutes systemd ends the process and starts it again, and `journalctl -u 'mh-scheduler@*'` says the watchdog did.
