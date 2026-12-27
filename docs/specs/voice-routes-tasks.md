# The task service and the other services say what they do

Part of `docs/specs/voice-everywhere.md`. A route declares its words with `src/meta_harness/spoken.py`.

## Why

A person retries, merges, restarts and cancels tasks, tells a task's agent something, and reads its runs and
reviews through the task service. The scheduler, the event service and the edge hold the rest of the routes a
person can call. Each needs its words, or a reason it has none, before Muxxy can find it by voice.

## What we want

- **The task service.** Every route a person can call in `tasks/service.py` and `tasks/questions.py` gets a
  `Spoken` entry, or an `Unspoken` one with why. `says` starts from the sentence of the console command that
  runs the route (`console/src/features/tasks/commands.ts` and the task commands it gathers).
- **Picking one of a task's attempts, or a round of its review,** is said by its number: "use the second
  attempt", "send round two's findings to be fixed". Those inputs are a `number`, and the route refuses a number
  the task doesn't have, with how many it has.
- **The scheduler and the event service.** Every route a person can call in `scheduler/service.py` and
  `events/service.py` gets an entry, or an `Unspoken` one with why. The kill switch, a sysadmin's, is spoken and
  is not `at_once`. It always asks first, whatever its button does.
- **Checking a task's budget again runs at once.** `POST /v1/tasks/{task_id}/budget` is `at_once` when the call
  carries no amount. That is `tasks.check_budget` in `AT_ONCE` (`console/src/features/speech/spoken.ts`). A call
  that sends an amount, such as raising the limit, still asks first, as every amount does.
- **`POST /v1/slots`** (`scheduler/service.py`) is `Unspoken`: only Muxxy's services call it, to ask for a place to run.
- **The edge** (`edge/app.py`). Its routes are all `Unspoken` for now, each with why:
  - Signing in and out, and the privacy and terms pages: a conversation needs a signed-in person.
  - Switching between the sysadmin and user views: the conversation runs under the view it opened with
    (`voice-pages.md`).
  - Logs, deploys, the version and who the person is: the planner has no client for the edge. A person reaches
    Logs and Deploys by opening their pages, which the page catalog holds. A later spec can give the edge a
    client (`clients.py`) and speak these routes.
- This spec empties `tests/spoken_waiting/tasks_and_others.txt` and deletes it.

Paths: src/meta_harness/tasks/service.py, src/meta_harness/tasks/questions.py, src/meta_harness/scheduler/service.py,
src/meta_harness/events/service.py, src/meta_harness/edge/app.py, tests/spoken_waiting/tasks_and_others.txt,
tests/tasks, tests/scheduler, tests/events, tests/edge

## Tests

- Every route a person can call in these services is spoken or `Unspoken`, once the list is gone.
- Picking an attempt by a number the task doesn't have is refused, with how many attempts it has.
- The kill switch's entry is a sysadmin's and is not `at_once`.
- Checking a task's budget again, with no amount, is `at_once`. Raising the limit, which sends an amount, asks
  first.
- Every edge route is `Unspoken`, with a reason.
