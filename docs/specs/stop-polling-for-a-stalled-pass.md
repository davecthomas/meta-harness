# Stop polling the screen for a stalled health pass

Fleshed out by a later agent. Two changes. They ship separately if that is easier.

## Why

The console reads `GET /v1/needs` every minute while it is open. Each read builds the whole list. The edge then warns that the read took over half a second. That warning is VL-16884.

Before 31 Dec 2026 the list had no timer. A `needs` or `config` event made the console read it again. `tests/planner/test_needs.py` failed if the read had a pace. Pull request 2218 deleted that rule and pointed the list at `HEALTH_PACE`, the Health page's 60 second timer. The comment on the new test says a stalled health pass sends no event.

A stalled health pass means the health pass has not finished for 2 minutes. On the next read, the list says Muxxy missed its last check. That line comes from the clock. The pass that would send an event is the one that stopped.

A read or an action already recomputes that decision from the clock, and refuses new work while the pass is late. The minute timer only makes the warning show with no click. The saved list also expires every 60 seconds, so each of those reads builds the whole list again.

The other timers are smaller. The Health page, its events section, and a goal with a health problem poll only while that page is open.

A process that has stopped working is a heartbeat's job. The screen waits for an event.

A process that exits is already restarted. The service units set `Restart=always`. What is missing is a process that stays up and stops making progress. Once a minute the planner writes three ages to Cloud Monitoring (`src/meta_harness/health/telemetry.py`). They say how long since the health pass finished, how long since it read events, and whether event delivery worked. `deploy/terraform/platform/health.tf` alerts on those ages. Nothing restarts the unit. The report covers the planner only.

## What to build

### The screen stops polling

Remove the minute timer from the Needs list. Read it again only on a `needs` or `config` event.

Remove the same kind of timer from the other reads added to notice a stalled pass:

- `GET /v1/sysadmin/health` uses `HEALTH_PACE`.
- `GET /v1/sysadmin/health/events` has its own 60 second timer. Its reason is that a quiet check and a finished pass record no event the page reads.
- `GET /v1/goals/{id}` uses `HEALTH_PACE` when the goal has a health problem.

Leave the health brief's timer. Its reason is different: a problem's change is told only to people who read the problems.

A dead event stream is already handled. While the stream is down, the console reads what is on screen every 15 seconds (`DOWN_MS` in `console/src/data.ts`), then once more when the stream opens.

Put back the test that the Needs read has no pace.

### A heartbeat restarts a stuck service

Run it outside the service it watches. A stuck planner must not be the thing that notices itself.

For each long-running service on the VM, notice when the process is up but has stopped making progress, and restart that unit.

The planner's three ages can start the planner's check. The other services need their own sign of life. systemd already restarts a process that has exited. This heartbeat is for one that has not.

The console does not poll for this, and it does not become an item in Needs you.

## Leave alone

- Making `GET /v1/needs` faster. After this, one real `needs` event can still be a slow read. That is a separate change.
- The server cache of the Needs list (`needs.served`), including its 60 second window.
- The check that drops that list when a health ask's `valid_until` has passed.
- Sending mail. Muxxy does not send mail.
- Restarting a machine. This restarts a service unit.

## Paths

- `console/src/features/overview/api.ts`
- `console/src/features/admin/api.ts`
- `console/src/features/goals/api.ts`
- `tests/planner/test_needs.py`
- `src/meta_harness/health/telemetry.py`
- `deploy/terraform/platform/health.tf`
- `deploy/vm/units/`
- The heartbeat, placed beside the units it restarts

## Checks

- The Needs read has no `every` pace, and the test that forbids one is back.
- The Health page, its events section, and a goal with a health problem do not read on a timer to catch a stalled pass.
- The health brief still has its timer.
- A service that exits still comes back from `Restart=always`.
- The heartbeat restarts a service that stays up and stops reporting.
- The console has no new read whose job is to notice that restart.
