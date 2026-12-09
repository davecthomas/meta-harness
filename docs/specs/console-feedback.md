# Quick feedback across the console

## Requirements

1. A control a person presses shows it is working in the next frame, before any service answers.
2. When the service answers, every part on screen that shows the changed thing shows its new state. No part waits
   for a read when the answer already holds that state.
3. A change made by Muxxy, another person or another tab shows on every open page within 2 seconds.
4. A failed action gives the control back, and says why and what to do next beside it.
5. An open page with nothing happening reads nothing, and a change reads only what it changed. A read of
   something no event describes names its own pace.
6. A read that a change sets off answers within 0.5 seconds at the edge, nine times in ten.
7. While the stream of changes is down, the console says its updates run late. It catches up when the stream
   returns.
8. Every page gets all of this from shared interfaces for reading, sending and hearing a change. A page holds no
   timer, signal or loading flag of its own.

## Where things are

- **Events.** A service sends an event within 0.2 seconds (`BATCH_WAIT_SECONDS`, `events/client.py`). Postgres
  NOTIFY wakes the stream (`events/service.py`, `/v1/events/tail`). Each line has an id, and the stream starts
  after any position it is given.
- **What an event changes.** `CHANGES` in `events/types.py` gives each event type the kinds of thing it changes:
  a task, an issue, a goal, the plan, the needs. Run events (a model call, a tool call) change none. Events about
  settings change none either: `config_changed`, `kill_switch_changed` and `github_connected` among them.
- **The console's stream.** `goalSync.ts` opens one stream for the work (`useWorkStream`), asking for the types
  in `WORK_EVENTS`, a copy of the types `CHANGES` gives a kind. A test holds the two equal. A goal's page and a
  plan's page open a second stream for the goal (`useGoalStream`), which asks for every event of the goal and
  its tasks.
- **What the console does with an event.** Any event on either stream reads again every shared read on screen
  (`readShown`, `data.ts`) and the needs. The goal's stream also tells every part of the goal's page to read
  again. The kinds in `CHANGES` are not used.
- **A stream that ends.** The stream's ticket lasts five minutes, and Cloud Run keeps a stream open for up to
  an hour (`edge/app.py`). One that ends after its ticket ran out is opened again at the newest event
  (`follow`). Events from the gap are never heard, and nothing is read again.
- **The shared store.** `useData(key, load, every)` (`data.ts`) keeps one copy and one read per key. `changed`
  reads a key again, and `put` shows an answer with no read. A change heard while a read is in flight joins that
  read, which the service may have answered before the change.
- **Signals.** An action's author picks how to say what changed: `changed(key)`, `reloadNeeds()`,
  `goalChanged()`, `workChanged()` or a `PLAN_CHANGED` event. 11 files listen for one by hand.
- **A pending state.** `ActionButton` shows a label while its send runs, and `ConfirmButton` shows its send
  running too. The test that holds this reads each button's own tag for a send. A send through a named handler
  passes it.
- **Rows.** The task service builds a task's row in two places: one for the list, and one for the task alone,
  which adds `retry`. The planner builds a goal's row in two places too.
- **Kept answers.** Each is kept by code of its own: the cost routes until the next harvest (`Kept`,
  `costs/api.py`), the goal list's costs for 30 seconds (`goal_costs.py`), a repo's checks for a while
  (`usual_checks`, `planner/service.py`).
- **The console's client** (`client.ts`) sends every read as a plain `fetch`. Each answer is marked `no-store`
  and is not compressed.

## Measured on production on 2026-12-09

Counted from the console's syntax tree, over 268 source files:

| | Count |
|---|---|
| Reads of a service | 198, in 95 files |
| Reads through the shared store | 14, in 10 files |
| Different reads outside the store | 83 |
| Files that each read the tasks list for themselves | 7 |
| Files that each read the goals list for themselves | 6 |
| Sends to a service | 133, in 54 files |
| Handlers given to an element that reach a send | 140 |
| ... through `ActionButton` or `ConfirmButton` | 32 |
| ... with a loading flag the page keeps itself | 49 |
| ... that only disable the control | 7 |
| ... that show nothing | 52 |

The edge's request log from 15:50 to 21:23 UTC:

| Read | Times | Half within | Nine in ten within |
|---|---|---|---|
| Every read | 29,859 | 0.47 s | 3.4 s |
| `/v1/goals` | 4,422 | 2.1 s | 11.6 s |
| `/v1/tasks` | 6,236 | 0.38 s | 2.5 s |
| `/v1/needs` | 1,645 | 1.3 s | 6.1 s |
| `/v1/repos/health` | 467 | 6.3 s | 25 s |
| `/v1/goals/{id}` | 1,409 | 1.4 s | 2.8 s |
| `/v1/goals/{id}/spend` | 2,020 | 0.93 s | 2.1 s |
| `/v1/goals/{id}/plan` | 1,642 | 0.95 s | 2.7 s |
| `/v1/goals/{id}/updates` | 741 | 2.3 s | 4.4 s |
| `/v1/goals/{id}/issues` | 1,398 | 1.1 s | 2.2 s |
| `/v1/overview/report` | 72 | 5.9 s | 16 s |

- The log read stopped at its limit of 30,000 lines, so the real count is higher. From 12:00 to 21:23 UTC the
  edge had 39 sends.
- Reads per minute: 18 in the middle minute, 220 in one minute in ten, 781 in the busiest. Of those 781, 489
  named one goal.
- 37% of reads took over a second.
- The console asked for the goals list in four forms and the tasks list in five, each a different filter over
  the same rows.
- With one request at a time on the VM, `/v1/goals` takes 1.0 to 1.4 seconds, and 0.4 to 0.85 with only open
  goals. Six at once take 1.6 to 1.8 seconds each. `/v1/tasks/{id}` takes 0.016 seconds, and `/v1/goals/{id}`
  0.22 to 0.30.
- `/v1/needs` takes 0.2 seconds for a user and 1.05 for an admin. Ten minutes earlier the same read took 2.2
  to 6.6 seconds. The cause is not known.
- The deployment has 71 goals, and 68 have ended.
- An event reached the browser 0.14 to 0.61 seconds after its own time. Half of 55 came within 0.34 seconds.
- A read that takes 0.002 seconds at the service takes 0.07 to 0.10 in the browser.
- Chrome sends identical reads one at a time. Eight reads of one address, sent together, ended between 0.09 and
  0.66 seconds. With `cache: "no-store"` on the request, all eight ended within 0.18.
- A stream of three open goals brought 55 events in 70 seconds while a task ran. One of them changes what a
  page shows.
- A read of the goals list is about 45 kB, of the needs 37 kB and of the tasks list 25 kB.
- The edge answered the Retry the owner pressed on a failed task in 0.03 seconds.

## What makes it slow

Most of the wait is in reads, and the console causes most of the reads. In order of weight:

- **An open goal or plan page reads everything again at each run event.** The goal's stream asks for every
  event, and each sets off every read on the page, every shared read and the needs. The busiest minute's reads
  are mostly one goal's page. Reads at once slow each other: `/v1/goals` takes 2.1 seconds in the log and 1.0 to
  1.4 alone.
- **Any event reads everything.** A change to one task reads the goals, the report and the repos again.
- **The same rows are asked for many ways.** Nine forms of two lists, by many parts of a page, each read by
  itself. Chrome queues the identical ones.
- **A change during a read is lost.** The read in flight may hold the old state, and no read follows it. A slow
  read makes this more likely. It is one way a need can stay on screen after its button worked.
- **Nothing answers the press** on 59 of 140 handlers. Another 49 are written by hand, each its own way.
- **A send's answer is dropped.** Retry answers with the task as it now stands. The page reads the lists again
  to learn the same thing.
- **Some reads are slow alone.** `/v1/repos/health` asks the code host for a repo's checks while the page waits,
  whenever its copy has aged, and reads each open goal's tasks. `/v1/goals` with no filter builds a row for all
  71 goals. `/v1/needs` reads each open goal's tasks from the task service. For an admin it then reads System
  health's part, which is 0.85 of its 1.05 seconds.
- **A stream that ends loses the events of the gap.**
- **No event reaches a settings page.** A Configuration tab showed version 6 after another tab saved version 7.

## The design

The event stream stays as it is. It is fast enough, and nothing about an event's schema changes. What changes
is what the console does at a press, with an answer and with an event, and how a service answers a read.

An API module describes each read and each send once. The store runs reads, `useAction` runs sends, and
`changes.ts` hears the stream. A page says what it shows and what a control does.

### 1. A read is described once

- `read<T>(path, about)` in `client.ts` returns a description of a read. Each read member of an API module
  returns one, such as `tasksApi.task(id)`. A description is not a promise, so a page cannot run it. Only the
  store can.
- The path with its query is the key. Two parts that ask for the same address share one read and one copy.
- `about` says what makes the answer out of date:
  - `on`: the kinds of change, in `CHANGES`' own words.
  - `goal` or `task`: the one goal or task the answer is about, when it is about one. A change that names
    another leaves it alone.
  - `row` or `rows`: that the answer is a task's or a goal's row, or a list of them (part 2).
  - `every`: a pace, only for a read that no event describes, or one that run events move about once a
    second, such as a running task's latest step. The description says why.
- `useData(description)` gives what `useData` gives now, with `refreshing`: true while the read runs again
  after a change. One shared component shows it on a part when it lasts over 0.3 seconds.
- A read with a question in it (choices as a person types, similar goals) is a read like any other. Its
  address holds the question.
- A form keeps its draft in the page. What it started from comes from the store.

What the store does:

- It reads a description when the first part shows it, and once for all parts.
- A change touches a read when the read's `on` has the change's kind, and they name the same goal or task or
  the read names none.
- A touched read on screen is read again. One on no screen is dropped, and read when a part next shows it.
- A change heard during a read makes one more read when that one ends.
- A tab out of view notes its changes and reads them when it is looked at.
- A failed read keeps what was shown and gives the reason, as now. While a part shows it, it is read again 30
  seconds later, since no change may come to read it sooner.
- An answer with no list where a list belongs fails the read the same way: the read's shape says so
  (`listed`).
- One path is read with one shape. Two members that read one path become one.
- Reads go out with `cache: "no-store"`, so Chrome sends them together.

### 2. A task and a goal are each one row

A task shows in the board, a goal's list, the menu and its own page. The store holds it once.

- A list's description gives the kind of its rows and `holds(row)`: whether a row belongs in the list. One
  function builds the query and `holds` from the same parameters. A list filtered by what only the service
  knows (whose move a task is, a search) gives no `holds`: it shows its rows' news, gains none, and is read
  again on any change of its kind.
- Rows that arrive in a list are no news of one row: a list never makes another list read again.
- When a row arrives, the store puts it in every list that has it. A list it no longer belongs in drops it. A
  list it now belongs in, and lacks, is read again: the order and the page are the service's.
- A row arrives in a send's answer, in a read of the row alone, or in a list.
- A row is replaced only by one read later. The store notes when each read began.
- A change that names a task reads that task's row, once, and no list. A change that names a goal does the same
  for the goal. A change of kind `task` that names only a goal reads that goal's task lists.
- The open goals are one read. Each part picks its statuses from it. Ended goals are read a page at a time by
  the part that lists them.
- On the service, one function builds a task's row and one a goal's. The list and the single route both serve
  it. What only the task's or goal's own page shows is read apart from the row.
- A person's send on a task answers with the task's row. A send on a goal answers with what the send did, and
  names `goal` in its `changes`: the goal's row is then read once.

### 3. A send is described once and run one way

- `send<T>(path, init, about)` returns a description of a send. Each send member of an API module returns one.
  A page cannot run it.
- `about` says what the answer means:
  - `row`: the answer is the task's or goal's row as it now stands. The store shows it at once.
  - `gone`: the row is deleted.
  - `changes`: what else the send changes, as kinds. The store reads these again at the answer.
- `useAction` is the only thing that runs a send. It gives `run`, `busy` and `failed`. A handler with several
  steps runs each send through that `run`, so the whole handler is one busy state.
- `busy` starts at the press. It ends once the answer is shown and the reads the send named have landed. A
  need's button says "Retrying…" until the need is gone.
- `ActionButton`, `ConfirmButton`, `ActionMenu` and `InlineField` (its switch and select included) are each built
  on `useAction`. A form submits with an `ActionButton`. A page uses these and writes no busy flag.
- A call site not yet moved runs its send through `notMovedSend`, which shows the answer as `useAction` does and
  leaves the call site its own busy flag. `data.test.tsx` lists those files apart from the reads, and the list
  only shrinks.
- A failure shows beside the control: the service's reason and what to do next. When no answer came back,
  `useAction` reads again what the send changes, then says which happened. The person is never told to reload.
- A send that names too little costs half a second and nothing else: the event arrives and reads the rest.

### 4. One stream, and the service says what changed

- `/v1/events/tail` takes `shown=true`: only events whose type changes something a page shows. A line is the
  event's `position`, `event_id`, `event_type`, `time_utc`, `task_id` and `goal_id`, with `changes`, the kinds
  from `CHANGES`. `goal_id` is the event's own, or its task's. A line carries no payload, tags or actor. This is
  the served line, and no event's schema changes.
- The kinds are `task`, `issue`, `goal`, `plan`, `needs`, `spend`, `report`, `repo`, `account`, `config`,
  `outside`, `users` and `health` (`CHANGED`).
- `changes.ts` opens that one stream while a person is signed in. For each event it tells the store the kinds,
  with the event's task and goal. Events that arrive together are told together.
- The goal's stream goes. A run event that changes nothing reads nothing.
- `WORK_EVENTS` and the test that holds it equal to `CHANGES` go. The console keeps no list of event types.
- `CHANGES` covers everything a page shows, settings included. A type names a kind when a route a page reads
  answers differently once the event is recorded. A type names none when it is read only as a line of a task's
  run log, when its only effect on a page is the answer to the request that sent it, or when it is a cost counted
  at the next harvest. A send that changes what a page shows emits an event that says so, so another tab hears
  it.
- An event reaches each console whose pages show what it changes. An event of a goal or a task reaches whoever
  may see that goal or task (`owners.event_clause`). A person's own account events reach that person (`OWN`).
  Configuration and outside-system events reach every console (`EVERYONES`): the line carries no payload, so
  nothing is told but that they changed. `users` and `health` events reach admins.
- When a stream opens, the store reads again everything on screen, once: it may have missed what changed before.
- While the stream is down the store reads everything on screen on one pace, and the console's frame says its
  updates run late. No page has a clock of its own for this.
- `GOAL_CHANGED`, `WORK_CHANGED`, `PLAN_CHANGED`, `goalChanged`, `workChanged` and `reloadNeeds` go as their
  callers move. Until then `changes.ts` sends the old signals too, so a page not yet moved still hears.

### 5. A read answers from what the service holds

- A route a page reads calls no other system while the page waits. `/v1/repos/health` keeps its answer, renews
  it in a pass, and drops it when an event changes a repo's base or checks.
- `Kept` moves out of `costs/api.py` to one module any route uses: an answer kept by what was asked and who may
  see it, built once when several ask together, and dropped by the kinds of change it names. A service hears
  those kinds from the event stream, through the same `CHANGES`. The goal list's costs and a repo's checks move
  onto it.
- `/v1/needs` for an admin keeps System health's part between health events.
- The edge compresses a JSON answer. A stream is left as it is.
- The edge logs a warning when reads of one path run over their time: one line for a path in an hour, with how
  many and the slowest. System health lists it like any other problem. The time is a setting with a safe
  default, checked at startup.
- Each read still over 0.5 seconds after the console's repeated reads stop is timed alone first, then fixed.
  The log above cannot say how much of a read's time was the route and how much was the wait behind others.

### 6. Tests

- The store's part turns every read member into a description, and the sends' part every send member. A call
  site not yet moved runs its description through `notMoved`, which gives the promise it had before.
- A test lists the files that call `notMoved`, the files that listen for an old signal and the files that set a
  timer for a read. No list may grow, and each ends empty. The scan of button tags goes.
- The store's tests: with the stream up and nothing changing, no read in an hour. One event makes the reads its
  kinds touch and no other. A change during a read makes one more. A row put shows in every list that has it.
  A stream that opens again reads everything shown once.
- A browser test presses a button whose answer is held back. The control is busy in the same frame. At the
  answer, every part shows the new row, and no read went out.
- `tests/events/test_changes.py` fails a kind no read is `on`, and a read `on` a kind no event gives.
- The edge's warning is how production says a read is slow, after this ships and from then on.

## Rules for the build

### Architecture

- A page talks to `useData`, `useAction` and the shared controls. It imports no client call, opens no stream and
  listens for no window event.
- What a read shows and what a send changes are said where the path is, in the API module, and at no call
  site.
- `CHANGES` is the one place that says what an event changes. The console and the services both act on it, and
  neither keeps a copy.
- The stream is the guarantee. A send's own description only makes the page right sooner.
- The type system holds the rule before any test does: a description cannot be awaited.
- Old and new code run side by side through a deploy. The event service ships `shown` and `changes` first. A
  console that gets a line with no `changes` reads everything shown, as now.

### Reuse

- Each read has one description, used by every part that shows it. Seven files read the tasks list today.
- A second place that builds the same row, the same list query or the same busy state is a finding. Move it
  into the shared one in the same pull request.
- The controls are one family on one hook. A new kind of control is built on `useAction` and goes in
  `components`.
- A kept answer on a service is `Kept`. A route writes no cache of its own.
- When an interface lacks what a page needs, the same pull request adds it to the interface.

### Performance

- Count reads before and after each part, from the edge's log, and put both numbers in the pull request.
- A change to one task costs one read of one row: about 0.02 seconds at the service, 0.012 for the task and
  0.008 for its run times, each measured alone.
- No part reads a list to learn one row.
- An answer that holds the new state is shown. It is never read again to confirm it.
- A read sends nothing the page does not show: open goals without ended ones, a page of a long list.
- A route's time is measured alone, on the VM, before and after it is changed.

## Out of scope

- How any page looks, beyond the busy state, the refreshing mark and a failure beside its control.
- A task's live run log, which stays a stream of its own on the task's page.
- A new event type's schema, or a change to one that has merged.
- Showing a send's result before the service answers. Half of the day's sends answered within 0.06 seconds,
  and the busy state covers the rest.

## Build order

1. **Stop the repeated reads.** A run's own events on the goal's stream read nothing. A change during a read
   makes one more read. Reads go out with `cache: "no-store"`. A need's button is busy from the press until the
   needs have been read again. Paths: `console/src/features/goals`, `console/src/features/overview`,
   `console/src/features/tasks`, `console/src/data.ts`, `console/src/client.ts`.
2. **What changed, from the service** (part 4): `shown` and `changes` on the tail, and `CHANGES` for settings.
   Paths: `src/meta_harness/events`, `tests/events`.
3. **One row builder** for a task and one for a goal (part 2). Paths: `src/meta_harness/tasks`,
   `src/meta_harness/planner`.
4. **The store** (parts 1, 2 and 6): `read`, `useData(description)`, rows, `changes.ts`, `notMoved` and the
   lists. Paths: `console/src`.
5. **Sends** (part 3): `send`, `useAction`, the controls. Paths: `console/src`.
6. **Kept answers and the slow reads** (part 5). Paths: `src/meta_harness/kept.py`, `src/meta_harness/planner`,
   `src/meta_harness/costs`.
7. **The edge's warning and compression** (part 5). Paths: `src/meta_harness/edge`.
8. **Each folder moves**, one pull request for each:

   | Folder | Reads outside the store | Sends | Handlers that show nothing |
   |---|---|---|---|
   | `features/goals` | 52 | 53 | 16 |
   | `features/tasks` | 26 | 27 | 3 |
   | `features/admin` | 17 | 16 | 7 |
   | `features/config` | 23 | 3 | 2 |
   | `features/plan` | 4 | 15 | 10 |
   | `components` | 10 | 4 | 0 |
   | `features/overview` | 11 | 2 | 1 |
   | `features/settings` | 8 | 1 | 14 |
   | `features/setup` | 7 | 1 | 3 |
   | `features/github`, `performance`, `repos`, `trackers`, `auth`, `keys`, `narratives`, `speech` and the top folder | 26 | 11 | 3 |

Step 1 stands alone and ships first. Step 4 needs steps 2 and 3 live, and step 5 needs step 4. Step 6 needs
step 2, and its list of slow reads is measured after step 1 is live. Step 7 stands alone. Step 8 needs steps 4
and 5.

## Planning it

Plan steps 1 to 7 as one task each. Steps 4 and 5 each change shared files and are not split. Step 8 is one
task for each row of its table. Each changes only the files in its own folder: it takes them off `notMoved`
and the old signals, and off the lists. So those tasks run together.

## Checks

- With a task running and a goal's page open, the console makes no read for a run event.
- A change heard during a read is followed by one more read of that key.
- Eight parts that show one read make one request.
- A description cannot be awaited: the type check fails a page that tries.
- A new file that calls `notMoved`, listens for an old signal or sets a timer for a read fails the lists' test.
- A control that runs a send and never reads `busy` fails it too.
- Pressing Retry on a need shows "Retrying…" in the same frame, the task's new row in every list at the answer,
  and the need gone when the needs land.
- A send that fails gives the control back with the reason beside it.
- A send with no answer reads again what it changes and says which happened.
- An event of kind `task` that names a task makes one read of that row. A list that has the row shows it, one
  it left drops it, and one it joined is read again.
- A row from a read that began earlier never replaces one from a read that began later.
- `/v1/events/tail?shown=true` sends only events whose type has a kind, each with `changes`. Without `shown` the
  stream is as before.
- A console given a line with no `changes` reads everything shown.
- A stream that opens after one ended reads everything shown once. While it is down the frame says so, and the
  store reads on its one pace.
- A tab that saves a configuration changes another tab that shows it, with no reload.
- `/v1/repos/health` answers with the code host unreachable, from what it kept.
- `/v1/tasks` and `/v1/tasks/{id}` serve the same row for a task, and the goals routes the same row for a goal.
- The edge logs one warning for a path whose reads ran over their time in an hour, and none for a path within
  it.
