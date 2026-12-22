# Every part of Muxxy reacts when something it depends on changes

## Why

VL-16721 waited on VL-16717. VL-16717 merged and closed on Dec 21, 2026. A day later VL-16721 was still on hold, and
its card still said VL-16717 was on hold.

No event was lost. Two other things went wrong:

- **The wait was kept as a sentence.** The hold recorded "it waits on …, which is on hold", and nothing that code
  could read about what it waited on. So no code could find the waiter when VL-16717 moved on.
- **Nothing was asked what ends the wait.** Code frees a waiter when the hold it waits on is lifted
  (`plan_holds.free_waiters`). When the awaited issue closes, is removed or moves to another goal, nothing frees it.

This is one case of a wider fault. A change is written in one place, and what depends on it is in another. Nothing
makes the author of either say how the two meet. So each kind of dependent misses changes:

| Who depends on a change | How it learns today | The gap |
|---|---|---|
| A page | The console's one stream of events | A write that records no event reaches no page. The needs watch finds some, up to 60 seconds late |
| A system action | A timer reads everything: 16 passes, from 2 seconds to 1 hour apart | Late by up to a turn at every step of a chain. A case with no rule waits forever, as VL-16721 did |
| A person | Needs, for their own work. A sysadmin's Inbox, for two kinds of event | A sysadmin is not told when a task in another user's goal stops stuck |

Nobody can see any of this happen. A service that drops an event, or has one refused, logs it under a name
System health leaves out (`problems.SKIPPED`). Nothing checks that a change had its event. The planner serves the
last turn of each of its passes, and no page shows it.

The delay is real and smaller than it looks. VL-16717's pull request merged at 6:20 PM CST. Its task closed at 6:27,
once the merge commit's checks had passed, and that wait is by design. Its issue was recorded closed at 6:29. Those
two minutes are the timer, and every later step in a chain waits for it again.

## The approach

**Records decide. Events say when to look.**

The console already works this way: it draws what the services serve, and reads again when an event names a change.
The services get the same split.

- A rule that reads the current records decides what Muxxy does next. It gives the same answer however it was
  asked: by an event, by the timer, or twice.
- An event only wakes the part that holds the rule. A service keeps the events it records in memory until they are
  sent, so a process that dies loses them. A lost event then costs one turn of the timer, never a wrong state.
- The timer stays, as the net under the events.

The other design, where the event carries the action, leaves a wrong state behind every lost, late or repeated
event. To be safe it needs each event written in the same transaction as its change, a kept place for every
subscriber, and every handler safe to run twice. Muxxy would still need the rules that read the records, to repair
what that missed. So the rules come first, and events make them quick.

Two kinds of reader follow:

| Reader | May it miss an event? | How it reads |
|---|---|---|
| A page, a kept answer, a pass that is woken | Yes: it reads the records again | The follower, below |
| A reader that makes one record from each event: milestones, System health, a sysadmin's Inbox | No | The log itself, as today. Milestones and System health keep their place beside their work, and the Inbox reads the last week |

## Where a change starts and who depends on it

Each row is a change that something else depends on. An event also tells every page that shows what it changed,
so a change with no event tells no page. "No event" is a gap this spec closes.

| Change | Its event today | The system action that must follow | The people told |
|---|---|---|---|
| A task changes status | `task_status_changed`, at every write | The goal turn tells and closes a closed task's issue, queues the tasks that waited on it and meets a goal with nothing left. It reads an ended planning or review run. The Task Manager gives a failed task its remedy. Admission starts a queued task | The goal's owner, in Needs |
| The Task Manager decides who has a task | `task_standing`. A stop is only logged | None | The goal's owner, in Needs. No sysadmin |
| A pull request merges or closes | `pull_request_merged`, `pull_request_closed` | The task of one a person merged or closed is ended. The goal turn files a merge's follow-ups | The owner, once, for their first merge |
| A base branch's checks ran | `base_check_ran` | The goal turn files or removes the fix issue. The Task Manager moves the tasks that waited on the base | Nobody |
| An issue joins, leaves or closes | `issue_added`, `issue_joined`, `issue_dropped`, `issue_closed` | The goal turn frees the issues and queues the tasks that waited on it, plans a new one, meets a goal with nothing left, starts a goal that waited | The owner, in Needs |
| An issue reopens | No event | The goal turn plans or runs it again | Nobody |
| An issue is held | No event | None | The owner, in Needs, once the needs watch finds it |
| An issue's hold lifts | `issue_released` for Run anyway alone. Plan again, an edit of the issue, a repo chosen and a person's step done send none | The goal turn frees the issues that waited on it, and its intake plans it | The owner, in Needs |
| A goal changes or is met | `goal_changed` for every change, `goal_met` | The goal turn starts a goal that waited on it. The Task Manager and admission hold or move its tasks | The owner. A user whose goal a sysadmin stopped gets a notice |
| A plan is saved, reviewed or approved | `plan_updated`, `plan_review_finished`, `plan_approved` | The approval sweeps its goal in the same request, which makes the tasks. The goal turn takes a YOLO goal's next step | The owner, in Needs |
| A Muxxy dev's change waits, is approved or is sent back | `approval_waits`, `approval_given`, `approval_sent_back` | The run goes on in the same request | Every sysadmin, in Needs. The dev, when it is sent back |
| The configuration is saved | `config_changed` | The tracker sign-in check and the label watch look again | Nobody: every console's pages change |
| A user's role, access or keys change | `user_role_changed`, `user_deprovisioned`, and the key and connection events | A former Muxxy dev's work ends | The user's own pages. Sysadmins, of a first sign-in |
| An outside system goes down or comes back | `outside_observed` | The Task Manager retries the tasks that waited on it | Nobody: every console's pages change |
| Muxxy logs an error or a warning | `service_problem` | System health keeps the problem and files its issue | Sysadmins, on the Health page and in the Inbox |
| A service loses an event, or saves a change with none | No event, and System health leaves the log line out | None | Nobody |
| Something changes in GitHub or Jira | None: Muxxy asks | Each turn reads it | As the change it leads to |
| Time passes: a wait's limit, a goal standing still | None | The timer's turn | As the change it leads to |

A dependent is declared in one place for its kind:

| Dependent | Declared in | What it gets |
|---|---|---|
| A page | `CHANGES` in `events/types.py`, as today | The kinds of data an event changes |
| A system action | `on`, where its pass starts | A wake, with what the events name |
| A person | `needs.py` for what they owe, `informs.BUILDERS` for a sysadmin's Inbox, `notices.KINDS` for one person once | A need, an Inbox item or a notice |

`signals.table()` builds the first table from these declarations and from `events/announced.py`. The design doc
holds what it builds, and a test fails when the two differ. So the map is read in one place and cannot go stale.

## The rule

1. **A change that others depend on is announced** by the code that makes it, once the change is saved.
2. **Whatever depends on it says so** in the one place for its kind.
3. **An event says when to look, never what to do.** The pass reads current records and decides from them, so a
   lost, late or repeated event does no harm.
4. **Everything that repeats says what wakes it**, or why no event can.
5. **The timer stays as the safety net**, on its own clock. Wakes never postpone it.
6. **A wait is stored as data:** what it waits on and what ends it, never only a sentence.
7. **A wake never makes a paid call or a retry happen more often.**
8. **Muxxy checks its own events:** that one sent arrives, that none was lost, and that each announced change had
   one. A failed check is a problem System health lists.

A test enforces each rule that code can break.

## The parts

### One follower: `events/following.py`

`Follower` reads the event service's live stream (`GET /v1/events/tail`) through `Remote.lines` and hands each event
to the subscribers that named its type. The stream already sends late commits, drops repeats and wakes when an
event commits.

- Each line it reads, including the keepalive sent every 5 seconds, counts as hearing the log. After 30 silent
  seconds the connection is lost (`quiet=30`).
- It starts at the newest position. After a lost connection it resumes 1,000 positions back, never before its first
  position, and skips the ids it has already handed out.
- It runs in every copy of a service, as kept answers do. A pass is woken only in the copy that leads, and that
  copy's first turn is the timer's.
- While the log cannot be read it tells its subscribers. Kept answers are dropped, as today, and passes go on by
  timer.
- The tail returns each event's `goal_id` when asked (`goals=true`), worked out from its task when the event does
  not name it. It does this today only for the console's stream. An event service from before this answers without
  it for the seconds of a deploy, and an event that names a task then wakes its passes for everything.
- `passes.every` runs it, one connection to a turn, so a lost connection is logged and tried again like any pass.
- `Follower.hear(event)` is the one way in, and a test calls it. `tests/settling.py` waits for the turns a wake
  started, so a test reads what an event promised.

`kept` hears from the follower, and its own read of the log every 2 seconds is deleted. That read can miss an event
that commits late.

Milestones, System health and a sysadmin's Inbox make a record from each event, so each keeps its own reader and
its place. `health/deploys.py` gets the one-minute wait that `health/store.py` has, because today it can miss a late
commit.

### Passes that wake: `passes.every`

`passes.every` requires one of two new arguments: `on`, the event types that wake the pass, or `why`, the reason no
event can. A pass with `on` has a turn that takes a `Woken`: `everything` on the timer, or the goals, tasks, issues
and repos the events name. The pass works out its own items from those names.

- An event that names none of them, such as `config_changed`, means `everything`.
- Turns of one pass never overlap. Events that arrive during a turn wait for the next, so ten closes in one goal
  make one turn.
- Woken turns start at least 10 seconds apart. A goal's turn reads its tracker and its pull requests, and this
  keeps a busy goal to six such reads per minute.
- A pass that wakes itself for the same item five times in a row stops waking for that item until the timer's
  turn, and Muxxy logs an error that names the event. A turn that changes nothing records nothing, so only a defect
  gets that far.
- A woken turn leaves an item to the timer when its last turn ended with an error, or when it waits on something
  asked again at each look. That keeps rule 7 for every retry.
- Work on a goal still runs as that goal's own work (`Work.for_goal`), so the right person pays.

### Announced changes: `events/announced.py`

One table maps each field that others depend on to the event that announces it:

| Field | Announced by |
|---|---|
| `issue_link`: `state`, `dropped`, `goal_id` | `issue_closed`, `issue_dropped`, `issue_added`, `issue_joined`, and a new `issue_reopened` |
| `issue_link`: `held_kind`, `held_cause` | `issue_released` for every lift, and a new `issue_held` |
| `goal`: `status` | `goal_changed`, `goal_met` |
| `task`: `status` | `task_status_changed` |

The table also names the functions that may write each field. Each returns what it changed, and its caller sends
the event once the write is saved, as `issue_added` is sent today. A test finds every other write. 29 functions
write the `issue_link` fields today, most of them in `planner/store.py`. Those that send no event go on a list that
only gets shorter.

Each new event names the kinds of page data it changes in `CHANGES`, so a page that shows a hold or a reopened
issue changes at once. Other fields are not covered: a title, a label, or the task an issue has, which
`issue_joined` and `task_created` already say. Nothing waits on a repo's learned rules: a coding run reads them as
it starts.

**The watch.** A writer can forget its event, and a process that dies loses the ones it held. So the planner checks
once per minute (`announced.watch`):

- Each reading holds the announced fields of every goal, of every issue of a goal that has not ended, and of every
  task that has not ended. A row that ended since the reading before is read once more.
- The watch compares the rows that both readings hold. A field that changed must have one of its events, naming
  the row, recorded since the reading before. An event gets one more turn to arrive.
- A change with no event is logged as a warning that names the field, the row and the missing event, marked as a
  defect of Muxxy's. System health lists it.
- The watch then records a new `change_found` event, which names the row and its goal or task. Every page that
  shows the row reads again, and the goal turn and the Task Manager wake for it.

The watch keeps its reading in memory, as the needs watch does. After a restart it starts from a new reading, so a
change made while the planner restarts is not checked. It records an event of its own and never the missing one: a
late original would then count twice in a reader that makes a record from each event.

### Waits as data: `waits.py`

One registry has an entry for each kind of wait: issue holds (`failures.HOLDS`), queued tasks' holds
(`scheduler/holds.py`), and the Task Manager's waits (`rules.GOES_STALE`, `ENDS_ITSELF`). The lists stay where they
are. Each entry says what ends the wait: an event, a time, a person, or a question asked again at each look. A test
fails a kind with no entry, and an entry whose event no pass names in `on`.

### People are told

A person is a dependent like any other. Three lists exist, and each new case goes in one of them:

| List | Who reads it | Decided from |
|---|---|---|
| Needs (`needs.py`) | The owner of the work. Every sysadmin, for what only a sysadmin can give in any user's goal | The records |
| A sysadmin's Inbox (`informs.BUILDERS`) | Every sysadmin. It asks nothing | One entry for each event type |
| Notices (`notices.KINDS`) | One person, once | Added by the code that makes the change |

The first new case: **a task in another user's goal stops stuck.** Today its owner reads it in Needs and no sysadmin
is told, though it may be the first sign that Muxxy is at fault.

- The Task Manager records a new `task_stopped` event where it logs a stop today (`stops.logged`): the task, its
  goal, the goal's owner, the cause and the reason.
- `informs.BUILDERS` gets an entry for it. The item names the owner and the task, says the reason, and links to
  the task. It shows as a notification on every sysadmin's open console.
- A sysadmin is not served an item about their own goal. Their Needs list already has it.
- The item is in the Inbox alone. System health keeps to the errors and warnings Muxxy logs, and a stopped task
  is its goal's own state.

### Muxxy checks its own events

Three checks. Each failure is a problem System health lists, beside every other error Muxxy logs.

| Check | How | A failure |
|---|---|---|
| An event that is sent arrives | Once per minute each follower records a `debug_ping`, the type that exists for checks, and times how long it takes to come back on its stream | Not back in 30 seconds: an error that names the service |
| No event is lost | The event client counts what it dropped and what the event service refused. Once it sends again it logs one error: how many, of which types, from when to when | That error |
| Each announced change had its event | The watch above | Its warning |

Today System health leaves out every line logged under `meta_harness.events`, because a client that cannot send
cannot report that it cannot. So a dropped event shows nowhere. From now on `problems.SKIPPED` names the client's
own lines alone, and the client logs what it lost under another name, once it can send.

**The Health page shows the three** in a part named Events, above its problems
(`GET /v1/sysadmin/health/events`, for sysadmins):

| Line | When good | Read from |
|---|---|---|
| Arrival | "Events arrive in 0.3 s", with when it was checked | The planner's own last check |
| Loss | "No event lost in the last day" | The problems the event client logged in the last day |
| Changes | "Every change had its event", with when the watch last ran | The problems the watch logged in the last day |

- A line that is not good gives its newest problem's own words and links to that problem's card on the page.
- The planner picks those problems by the file that logged them, which System health keeps.
- Opening the part lists the planner's passes, which are all the passes that wake. For each: what wakes it, or why
  no event can; how many turns an event started and how many the timer started since the planner started; when it
  last ran; and its last error.
- The page reads the part again once per minute, because the checks record no event a page reads.

No page lists events. The log holds 167 kinds of event, down to each tool call, and a list cannot show the one
that is missing.

## What each pass does

| Pass | Timer | Woken by |
|---|---|---|
| Goal turn: release, sweep, reviews, plans | 60 s | `task_status_changed`, `issue_closed`, `issue_dropped`, `issue_added`, `issue_reopened`, `issue_released`, `base_check_ran`, `goal_met`, `change_found`, `goal_changed` when the status changed |
| Task Manager | `MH_SUPERVISOR_SECONDS`, 60 s when not set | `task_status_changed`, `pull_request_merged`, `issue_closed`, `base_check_ran`, `outside_observed`, `config_changed`, `change_found`, `goal_changed` when the status changed |
| Former Muxxy devs | 300 s | `user_role_changed`, `user_deprovisioned` |
| Label watch | set by the sysadmin | `config_changed`, `goal_watch_set` |
| Tracker sign-in check | 15 s | `config_changed` |
| Following events | one connection to a turn | Timer only: it is what hears the events |
| Events check, new | 60 s | Timer only: it is what checks that an event arrives |
| Watch on announced changes, new | 60 s | Timer only: it finds a change no event said |
| Admission | `MH_ADMISSION_SECONDS`, 3 s when not set | Timer only: it ranks the whole queue each time, and 3 seconds is quick enough |
| Milestones | 15 s | Timer only: it reads the log itself and keeps its place |
| Needs watch | 60 s | Timer only: it finds what changes with time |
| Repo lessons | 1 hour | Timer only: it learns once a day from each repo's work |
| Outside watch, shipped version, repo health, cost harvest, run folders | 30 s to 1 hour | Timer only: they read GitHub, Google Cloud, status pages or the disk |

**The goal turn stays one pass, and the timer's turn is today's turn, unchanged.** Its parts rely on their order: a
goal whose review passed is planned in the same turn. They also share a lock that cannot be taken twice. A woken
turn runs only the steps of the named goals, in the same order: the sweep of one that is active or out of budget,
the review turn, the plan turn, and the collecting of a paused goal's plan. Release is the exception. It checks
every waiting goal, because `goal_met` names the goal that ended and not the ones waiting on it, and the check reads
only the database.

The planner names the goals of a wake: the goal an event names, the goal that holds an issue it names, each goal
with an issue that waits on that issue (`held_cause`, `depends_on`, `plan_depends_on`), and each goal that works in
a repo it names. `plan_approved` wakes nothing: the approval sweeps its goal itself.

The rest of the sweep's turn runs on the timer's turn only:

| Part | Why no wake |
|---|---|
| Goal updates, the Overview report | Each turn may pay for a model call |
| System health, its assignee match and its filing | It reads events a minute old |
| Follow-ups of goals no sweep covers, security alerts, the pick-up recheck, task naming | Hourly or daily work, or work no other part waits on |

**A woken Task Manager turn still lists every open task**, because a task's standing depends on the tasks it waits
for. It decides only the named tasks and those blocked by them. `base_check_ran` names every open task in its repo,
and `goal_changed` every open task of its goal. Only a timer turn clears old standings and replaces the counts the
Task Manager's page shows. A woken turn that cleared standings would delete every other task's retry count.

## The reported fault

- **The release rule.** `plan_holds.release_over(conn, goal_id)` replaces `free_waiters`. An issue held with
  `held_wait:<ref>` stays held only while `<ref>` is open, in the same goal, not removed, and itself held as
  `plan_problem`. The rule repeats until it frees nothing, so a chain ends in one call. The sweep runs it before
  taking in issues, and `lift` runs it in its own transaction. `issue_released` is sent for each issue it frees.
- **Plan again that starts no run.** `lift` returns every hold it lifted, with reason and cause. `restore` puts all
  of them back, so no waiter is freed by mistake and each keeps its cause. Today `restore` puts back one hold and
  drops its cause. `issue_released` is sent once the outcome is known.
- **The card.** `actions.lifted_by`, `actions.asks` and `said.held_text` read `held_cause` for a `plan_problem` hold.
  `said.plan_wait`, `said.plan_wait_of` and their patterns are deleted. A wait on a held issue offers no Plan again,
  because it ends by itself.
- **Older holds.** For 19 hours on Dec 21, 2026, a hold for a wait recorded no cause, and named the issue it
  waited on by its title. VL-16721's is one. A migration lifts each of them once: a `plan_problem` hold with no
  cause whose reason says it waits on an issue that is on hold. Its goal's next intake plans it again, and a plan
  that still has the problem holds it again, with its cause. That is one planning run for each goal with such a
  hold. Matching a title to an issue could free the wrong one.

## Order of work

Five pull requests. Each ships alone.

1. **The reported fault**, as above.
2. **The follower and waking passes:** `Follower`, `goal_id` on the tail, `on` and `why`, `kept` on the follower,
   and the late-commit fix in `health/deploys.py`. Every pass declares its `on` or its `why`. Former Muxxy devs, the
   label watch and the tracker sign-in check wake. The goal turn and the Task Manager keep their timers, on a list
   of passes still to move. The first two checks come with it: the events check, and the event client's line for
   what it lost.
3. **The goal turn and the Task Manager wake.** First check that each model call their turns can make is asked once
   for each fact: sizing, the issue builder, repo picking, splitting, plan suggestions, the completing summary, the
   writing pass of a follow-up or a tracker comment, the runs a turn starts, and the Task Manager's reading of a
   failure. One that is asked again at each turn runs on the timer's turn only.
4. **Every change is announced:** `events/announced.py`, `issue_held` and `issue_reopened` and `issue_released` at
   each write that sends none today, the test on writes, and the watch with its `change_found` event.
5. **Every dependent is declared and shown:** the registry of waits, `signals.table()` in the design doc, the
   sysadmin's Inbox item for a task that stops in another user's goal, and the Health page's Events part.

## Done when

- A held issue is freed when the issue it waits on closes, is removed, moves to another goal, or has its hold lifted.
  A chain of three is freed in one sweep.
- Plan again that starts no run leaves the issue and its waiters held, with the same reasons and causes.
- With the planner's and Task Manager's timers off, events alone lead from a task's recorded close to its issue
  closing, and to a task that waited on it being queued.
- With the same timers off, events alone lead from a held issue's recorded close to its waiter being freed, and to
  that waiter's planning run starting.
- With the same timers off, a goal that waits on another starts when that one is met.
- With the follower off, the timers reach the same state.
- A late event still wakes its pass, and one read twice wakes it once.
- Steady events do not delay the timer's turn.
- A woken turn leaves the standing of every task it was not asked about unchanged.
- Twenty wakes for one goal make no more paid calls than one timer turn, and a goal whose last turn failed is not
  woken.
- A page that shows an issue changes when the issue is held, released or reopened, with no wait for the needs
  watch.
- A sysadmin's Inbox shows a task that stopped stuck in another user's goal, and none of their own.
- An events check that does not come back in 30 seconds is a problem System health lists. So is an event the client
  dropped, once the client sends again.
- A write to an announced field that sends no event is a problem System health lists within two turns of the
  watch, and the page that shows the row changes then.
- The Health page's Events part gives the three lines. One that is not good gives its problem's words and links to
  its card.
- Tests fail a pass with neither `on` nor `why`, a kind of wait with no entry, a write to an announced field
  outside the named functions, and a design doc whose table of changes differs from the declarations.

## Out of scope

- **Webhooks from GitHub and Jira.** Muxxy still learns of a change made outside it by asking. A webhook needs a
  public address and signing secrets, so it is its own spec. It would record an event, and these passes would already
  listen.
- **The short-lived caches** of roles, trust, keys and settings. They last 5 to 30 seconds, and they decide access and
  who pays. Moving them to `kept.Answers` is its own spec.
- **A message broker, or events written in the same transaction as the change.** The rules read the records and the
  timers cover a lost event, so no action depends on one arriving.
- **A count, for each pass, of what its timer found that an event should have brought.** Every pass would need code
  to tell the two apart. The watch on announced changes finds the same gap in one place, from the records.
- **A page that lists events.** The Health page's three lines say whether events work, and a list cannot.
- **Rebuilding state from events.** The tables stay the record.
