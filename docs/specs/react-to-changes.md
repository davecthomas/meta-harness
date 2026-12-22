# Every part of Muxxy reacts when something it depends on changes

## Why

VL-16721 waited on VL-16717, which merged and closed on Dec 21, 2026. A day later VL-16721's card still said VL-16717
was on hold and asked a person to act. Muxxy had recorded the close as an event. Nothing in the planner was listening.

That is one case of a wider fault. Muxxy keeps an ordered log of events, and the console follows it. The services
mostly do not. They learn of each other's changes in other ways, and each has a gap:

| How a service learns of a change today | Where | The gap |
|---|---|---|
| A timer looks at everything | 16 passes, from 2 seconds to 1 hour apart | Late by up to a full turn, at every step of a chain |
| Code written for one case frees one waiter | `plan_holds.free_waiters` | A case with no code waits forever, as VL-16721 did |
| A stored sentence is read back | `said.plan_wait` | It says what was true when it was written |
| Everything is compared with a minute ago | `needs.watch` | Some writes record no event, so no service can react to them |

The delay adds up. VL-16717's pull request merged at 6:20 PM CST, its task closed at 6:27, and its issue was recorded
as closed at 6:29.

## The rule

The console already has the right rule: a read names the changes that make it out of date, and a timer is only for
what no event says, with the reason beside it. **The services get the same rule.**

1. **Everything that repeats says what wakes it**, or why no event can.
2. **An event says when to look, never what to do.** The pass reads current records and decides from them, so a lost,
   late or repeated event does no harm.
3. **The timer stays as the safety net**, on its own clock. Wakes never postpone it.
4. **A change that others wait on is announced** by the code that makes it.
5. **A wait is stored as data:** what it waits on, never only a sentence about it.
6. **A wake never makes a paid call, or the retry of a failed call, come sooner.** Each keeps its own stored wait.

A test enforces each rule that code can break.

## The parts

### One follower: `events/following.py`

`Follower` reads the event service's live stream (`GET /v1/events/tail`) and hands each event to the subscribers that
named its type. The stream already sends late commits, drops repeats and wakes when an event commits. `kept` moves to
the follower and its own loop is deleted.

- Each line it reads, including the keepalive sent every 5 seconds, counts as hearing the log. After 30 silent seconds
  the connection is lost. It also checks at each line whether its process is stopping, so it never holds up a deploy.
- It reads the newest position before it connects. After a lost connection it resumes 1,000 positions back, never
  before its first position, and skips the ids it has already handed out.
- While the log cannot be read it tells its subscribers. Kept answers are dropped, as today, and passes go on by
  timer.
- The event service returns each event's `goal_id`, worked out from its task when the event does not name it. It does
  this today only for the console's stream.

Milestones and System health turn events into records, so each must move its saved position together with its own
work. They keep their readers and positions. `health/deploys.py` gets the one-minute wait that `health/store.py` has,
because today it can miss a late commit.

### Passes that wake: `passes.every`

`passes.every` requires one of two new arguments: `on`, the event types that wake the pass, or `why`, the reason no
event can. The turn is given a `Woken`: `everything` on the timer, or the goals, tasks and issues the events name.

- An event that names no goal, task or issue, such as `config_changed`, means `everything`.
- `base_check_ran` means every open task in its repo, since all of them wait on that base branch.
- An issue leads to the goal that holds it and to each goal with an issue that waits on it (`held_cause`,
  `depends_on`, `plan_depends_on`).
- Turns of one pass never overlap. Events that arrive during a turn wait for the next, so ten closes in one goal make
  one turn.
- Woken turns start at least 10 seconds apart. This limits the calls to Jira and GitHub.
- A pass that wakes itself for the same item five times in a row stops waking for that item until the timer's turn,
  and Muxxy logs an error that names the event.
- Work on a goal still runs as that goal's own work (`Work.for_goal`), so the right person pays.

### Counting what events missed

When a timer turn finds work that a recorded change should have brought, it calls `Woken.caught(item)`. A minute later
Muxxy looks in the log for an event about that item that the pass listens for, sent since the last timer turn and by
something other than this turn. Finding one means the timer was only quicker. Finding none counts as a miss, shown on
the Health page by pass.

Changes found by asking Jira or GitHub, and changes that come with time, are not counted. A miss is a count and files
no issue, because a false report would start paid work.

### Announced changes: `events/announced.py`

One table maps each field that others wait on to the event that announces it:

| Field | Announced by |
|---|---|
| `issue_link`: `state`, `dropped`, `goal_id`, `task_id` | `issue_closed`, `issue_dropped`, `issue_added`, `issue_joined`, and a new `issue_reopened`, since a reopen sends nothing today |
| `issue_link`: `held_kind`, `held_cause` | `issue_released` for every lift, and a new `issue_held` |
| `goal`: `status` | `goal_changed`, `goal_met` |
| `task`: `status` | `task_status_changed` |
| `repo_rule` | A new `repo_rule_changed` |

The table in the code also names the functions that may write each field, and each sends its event after its
transaction commits. A test finds every other write. Those that exist today go on a list that only gets shorter. Other
fields, such as a title or a label, are not covered.

### Waits as data: `waits.py`

One registry has an entry for each kind of wait: issue holds (`failures.HOLDS`), queued tasks' holds
(`scheduler/holds.py`), and the Task Manager's waits (`rules.GOES_STALE`, `ENDS_ITSELF`). Each entry says what ends
the wait: an event, a time, a person, or a question asked again on each look. A test fails a kind with no entry, and
an entry whose event no pass subscribes to.

## What each pass does

| Pass | Timer today | Woken by |
|---|---|---|
| Goal turn: release, sweep, reviews, plans | 60 s | `task_status_changed`, `issue_closed`, `issue_dropped`, `issue_added`, `issue_reopened`, `issue_released`, `plan_approved`, `goal_met`, `goal_changed` when the status changed |
| Task Manager | `MH_SUPERVISOR_SECONDS` | `task_status_changed`, `pull_request_merged`, `issue_closed`, `base_check_ran`, `outside_observed`, `config_changed` |
| Former Muxxy devs | 300 s | `user_role_changed`, `user_deprovisioned` |
| Label watch | set by the sysadmin | `config_changed`, `goal_watch_set` |
| Tracker sign-in check | 15 s | `config_changed` |
| Goal updates, Overview report | in the sweep's turn | Timer only: each turn may pay for a model call |
| System health, its assignee match and its filing | in the sweep's turn | Timer only: it reads events a minute old |
| Follow-ups, security alerts, pick-up recheck, task naming | in the sweep's turn | Timer only: hourly or daily work, or work no other part waits on |
| Admission | 3 s | Timer only: it ranks the whole queue each time, and 3 seconds is quick enough |
| Milestones | 15 s | Timer only: it reads the log itself |
| Needs watch | 60 s | Timer only: it finds what changes with time |
| Repo lessons | 1 hour | Timer only: it learns once a day from each repo's work |
| Outside watch, shipped version, repo health, cost harvest, run folders | 30 s to 1 hour | Timer only: they read GitHub, Google Cloud or the disk |

**The goal turn stays one pass, in today's order.** Its parts rely on that order: a goal whose review passed is
planned in the same turn. They also share a lock that cannot be taken twice. A woken turn runs the same steps for the
named goals only, except release. Release checks every waiting goal, because `goal_met` names the goal that ended and
not the ones waiting on it, and the check reads only the database. The timer-only rows of the sweep's turn become
passes of their own, so a wake does not run them.

**A woken Task Manager turn still lists every open task**, because a task's standing depends on the tasks it waits
for. It decides only the named tasks and those blocked by them. Only a timer turn clears old standings and replaces
the counts the Task Manager's page shows. A woken turn that cleared standings would delete every other task's retry
count.

## The reported fault

- **The release rule.** `plan_holds.release_over(conn, goal_id)` replaces `free_waiters`. An issue held with
  `held_wait:<ref>` stays held only while `<ref>` is open, in the same goal, not removed, and itself held as
  `plan_problem`. The rule repeats until it frees nothing, so a chain ends in one call. The sweep runs it before
  taking in issues, and `lift` runs it in its own transaction.
- **Plan again that starts no run.** `lift` returns every hold it lifted, with reason and cause. `restore` puts all of
  them back, so no waiter is freed by mistake and each keeps its cause. `issue_released` is sent once the outcome is
  known.
- **The card.** `actions.lifted_by`, `actions.asks` and `said.held_text` read `held_cause` for a `plan_problem` hold.
  `said.plan_wait` and its patterns are deleted. A wait on a held issue offers no Plan again, because it ends by
  itself.
- **Older holds.** A migration fills `held_cause` where the reason names exactly one issue of the same goal, by key or
  by the start of its title. Any other keeps its Plan again button.

## Order of work

Each step ships alone.

1. **The reported fault**, with `issue_released` sent for every lift.
2. **The foundation:** `Follower`, `goal_id` on events, `on` and `why`, and the late-commit fix in
   `health/deploys.py`. Every pass declares its `why` or `on`; the goal turn and the Task Manager keep their timers
   for now, on a list of passes still to move.
3. **The goal turn wakes.** First list its paid calls and its retries of failed calls, and give a stored wait to each
   that has none.
4. **The Task Manager wakes**, after the same check. A failure its model could not read is one such call: today only
   the timer spaces its tries.
5. **Announced changes, the registry of waits, and the count of misses.**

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
- Twenty wakes for one goal make no more paid calls than one timer turn.
- Tests fail a pass with neither `on` nor `why`, a kind of wait with no entry, and a write to an announced field
  outside the named functions.

## Out of scope

- **Webhooks from GitHub and Jira.** Muxxy still learns of a change made outside it by asking. A webhook needs a
  public address and signing secrets, so it is its own spec. It would record an event, and these passes would already
  listen.
- **The short-lived caches** of roles, trust, keys and settings. They last 5 to 30 seconds, and they decide access and
  who pays. Moving them to `kept.Answers` is its own spec.
- **A message broker, or events written in the same transaction as the change.** The timers cover a lost event, and
  the count of misses will show whether that is enough.
- **Rebuilding state from events.** The tables stay the record.
