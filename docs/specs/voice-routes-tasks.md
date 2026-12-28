# The task service and the other services say what they do

Part of `docs/specs/voice-everywhere.md`. A route declares its words with `src/meta_harness/spoken.py`.

## Why

A person retries, merges, restarts and cancels tasks, tells a task's agent something, and reads its runs and
reviews through the task service. The scheduler, the event service and the edge hold the rest of the routes a
person can call. Each needs its words, or a reason it has none, before Muxxy can find it by voice.

## What we want

- **The task service.** Every route a person can call in `tasks/service.py`, `tasks/questions.py` and
  `tasks/approval_api.py` gets a `Spoken` entry, or an `Unspoken` one with why. `approval_api.py` has four
  routes on `tests/spoken_waiting/tasks_and_others.txt`: `GET /v1/tasks/{task_id}/approval` and
  `POST /v1/tasks/{task_id}/approval/review`, `.../send-back` and `.../yolo`. `says` starts from the sentence
  of the console command that runs the route (`console/src/features/tasks/commands.ts` and the task commands
  it gathers). A round and a finding are the numbers in **Picking one** below.
- **Picking one of a task's attempts, or a round of its review,** is said by its number: "use the second
  attempt", "send round two's findings to be fixed". Picking an attempt goes through
  `POST /v1/tasks/{task_id}/messages` with `when: choose`. That entry keeps `text` as words, and no new route is
  added. `_choosable` in `tasks/service.py` refuses a number the task doesn't have, and its refusal says how many
  attempts the task has. The review-round routes take `round_no` as an int path value and refuse a round the
  task doesn't have.
- **The scheduler and the event service.** Every route a person can call in `scheduler/service.py` and
  `events/service.py` gets an entry, or an `Unspoken` one with why. The kill switch, a sysadmin's, is spoken and
  is not `at_once`. It always asks first, whatever its button does.
- **Checking a task's budget again runs at once.** `POST /v1/tasks/{task_id}/budget` does two things. `action:
  raise` with no amount is `at_once`. That is `tasks.check_budget` in `AT_ONCE`
  (`console/src/features/speech/spoken.ts`). `action: end` always asks first, even with no amount: it ends the
  task. A call that sends an amount still asks first, as every amount does. `voice-find.md` says the same.
  `Spoken.at_once` is one flag for the whole entry, so one choice value must be able to force a question: the
  entry names `end` as a value that asks first, and `planner/talk_actions.py` asks first when the call carries
  such a value, even on an `at_once` entry.
- **`POST /v1/slots`**, `POST /v1/slots/{run_id}/release` and `POST /v1/slots/{run_id}/start-failed`
  (`scheduler/service.py`) are `Unspoken`. Only Muxxy's services call them, to get a place to run, give it back
  or report a failed start.
- **`POST /v1/tasks/{task_id}/workflow-change/approve`** is `Unspoken`: a person approves the change on the task's
  page, where they see its files and digest.
- **The edge** (`edge/app.py`). Its routes are all `Unspoken` for now, each with why:
  - Signing in and out, and the privacy and terms pages: a conversation needs a signed-in person.
  - Switching between the sysadmin and user views: the conversation runs under the view it opened with
    (`voice-pages.md`).
  - The sign-in config, the stream and talk tickets, health and the cloud page: only the console and the probes
    call them.
  - The proxy `/v1/{rest:path}` and the page route `/{path:path}`: they pass a request to another service or
    serve the console. The words belong on the routes they reach.
  - Logs, deploys, the version and who the person is: the planner has no client for the edge. A person reaches
    Logs and Deploys by opening their pages, which the page catalog holds. A later spec can give the edge a
    client and speak these routes.
- **Agent Chat.** The chatroom service is its own app (`chatroom/service.py`). `tests/test_spoken_routes.py`
  does not build it, so its routes are invisible. Add it beside the task, scheduler, event and edge apps. The
  14 routes in `chatroom/api.py` and `GET /health` in `chatroom/service.py` each get a `Spoken` entry or an
  `Unspoken` one with why. The 14 are: room, cleanup preview and run, entries, search, post, an entry's draft
  read and ask, an entry's decision, a proposal's decision, set agents, retry setup, compare and stop a
  comparison. They are `Unspoken` for now, with the edge's reason: the chatroom serves no `/v1/spoken` and the
  planner has no client for it. The intake routes depend on `worker`, which `spoken.SERVICE_DEPENDENCIES` does
  not name. Add `worker` to it so the callable rule leaves them out.
- This spec empties `tests/spoken_waiting/tasks_and_others.txt` and deletes it.

Paths: src/meta_harness/tasks/service.py, src/meta_harness/tasks/questions.py,
src/meta_harness/tasks/approval_api.py, src/meta_harness/scheduler/service.py,
src/meta_harness/events/service.py, src/meta_harness/edge/app.py, src/meta_harness/chatroom/api.py,
src/meta_harness/chatroom/service.py, src/meta_harness/spoken.py, src/meta_harness/planner/talk_actions.py, tests/test_spoken_routes.py, tests/spoken_waiting/tasks_and_others.txt,
tests/tasks, tests/scheduler, tests/events, tests/edge, tests/chatroom

## Tests

- Every route a person can call in these services is spoken or `Unspoken`, once the list is gone.
- Picking an attempt or a review round by a number the task doesn't have is refused. The attempt refusal says
  how many attempts the task has.
- The kill switch's entry is a sysadmin's and is not `at_once`.
- Checking a task's budget again, `action: raise` with no amount, is `at_once`. `action: end` asks first.
  Raising the limit, which sends an amount, asks first.
- The four approval routes are spoken or `Unspoken`.
- Each of Agent Chat's person routes is spoken or `Unspoken`, and the route test reads the chatroom app.
- "Retry the export button task", "Merge the export button task" and "Turn on the kill switch" are this
  build's key cases. The kill switch asks first.
- Every edge route is `Unspoken`, with a reason.
