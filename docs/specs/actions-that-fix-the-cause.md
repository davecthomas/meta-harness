# Every action changes what stopped the task

## Why

A task ran out of turns on the standard model. Muxxy ran it again on the strongest model, which worked for 1 hour 51
minutes and had done 6 of its 10 checks when a person canceled it. The task's page then offered one button, Retry: the
same issue, on the same model, from the start. The issue was too big for one run, Muxxy had the evidence, and the page
offered the one step that ignores it. The two runs cost $13.65 and opened no pull request.

Muxxy already has rules that map a cause to what fixes it (`supervisor/failures.py` `CAUSES`). They fall short for one
reason: **nothing checks that an action changes what stopped the task, neither when it is offered nor when it is
pressed.** Everything below follows from that.

## What goes wrong today

These come from running the real rules (`rules.decide`, `moves.served`, `unstick_api.step_for`, `aside_api.restart`)
over all 57 causes, with the records the tests use, once Muxxy's own tries are used. They are not production counts.

| Situation | What Muxxy does |
|---|---|
| A failed task, no pull request | The task's page offers Retry for 56 of the 57 causes. For 15 of them a retry alone changes nothing: `DiskLimit`, `max_turns`, `turn_limit`, `max_minutes`, `time_limit`, `nothing_changed`, `sandbox_blocked`, `NoModelKey`, `GrantMissing`, `RepoNotInstalled`, `HarnessConfigError`, `ImageMissing`, `NotAMuxxyDev`, `spend_limit`, `goal_budget_ended`. `needs_work` is a 16th until the change it waits for merges. |
| A canceled task with no open pull request | The page offers Retry for all 57 and shows no diagnosis: `moves._served` adds it by status, and `explain.diagnose` returns nothing for a canceled task. |
| A healthy run a person canceled | Retry starts from the base. `failures.goes_on` is false for any task that is not `failed`, so the run's work is lost. |
| A canceled task in a goal that lists its issues by label | The next sweep starts it again by itself (`sweep._retake`), whether or not its cause is gone. In a watching goal, or for an issue added by hand, it stays canceled for good. That sweep skips an issue that has a task. |
| Edit the issue, then Retry | The run gets the old text. `store.requeue` writes no description; only `_remake` does. |
| The same stop again after a person's Retry | Retry is offered again. A person's Retry resets the task's counters, and nothing records that it was tried for this cause. |
| A failure Muxxy cannot read | It counts as one a new run can lift, so Retry is offered every time. |
| The pull request merged, then checks failed on the default branch (the five `merge_checks_*` causes) | Retry is offered. The new run finds the pull request merged and closes the task, so the button fixes nothing it names. |
| Unstick | It presses Retry for `HarnessConfigError`, `ImageMissing`, `NotAMuxxyDev`, `spend_limit` and `goal_budget_ended`, for every such task of the goal at once. |
| A goal with no budget left | The offered moves do not change. The retry is queued and then held for the goal's budget. |

`fix_spend_used` is wrong the other way. Its row says a new run "stops at it again". That is true of Muxxy's own retry,
which keeps the count of what the task spent. A person's Retry starts the count from nothing, so it can pass. One `lift`
per cause cannot say both.

The choice of an action is made in `rules.py`, `moves.py`, `too_large.py`, `explain.py`, `actions.py`, `auto_split.py`,
`unstick_api.py`, `aside_api.py`, `health_api.py` and `store.py`, and again in the console's `Remedies.tsx`,
`needActions.tsx` and `TaskManagerPanel.tsx`.

## The rule

1. **An action is offered only when it changes what stopped the task,** or when what stopped it is over and the task
   only has to start again.
2. **The same check runs when it is pressed.** A person, Muxxy, Unstick and a caller of the API get the same answer.
3. **What stopped a task is kept until a step answers it.** A cancel, a retry and a restart do not erase it.
4. **A step that did not work is not offered again for the same stop.** The next one is.
5. **One press does the whole job.** No button is "do this, then press Retry". When a step only removes what is in the
   way, its press is also the go-ahead: Muxxy notes it on the stop, and the task starts by itself once the way is clear.
6. **Every stopped task has an owner and a next step.** When no person's step helps, the page says who has it and what
   they wait for, and offers no button that pretends otherwise.
7. **Muxxy never merges what no review passed.** Only a person can, with Merge as it is.

This makes first principle 5 (a failing step changes) and 6 (each action does the whole job) hold in every state.
Principle 8 (a person can always decide differently) stays, with one clarification in the design: a person decides
differently by changing the issue, the model, the limit or the setting, or by ending the work. Muxxy offers no button
that repeats a run it knows will stop the same way.

## One home: `src/meta_harness/stop_steps/`

One package decides every next step for a stopped task. It is a separate concern with one interface, and it is not a
separate deployed service. The check at the press writes in the same transaction that locks the task's row, which a call
to another service cannot do. The task's page, Needs you, the Task Manager and the scheduler all need its answer, so a
service that did not answer would leave every page with no buttons.

| Module | Holds |
|---|---|
| `table.py` | The table below: each reading of a failure, its condition, and its steps in order. |
| `conditions.py` | Each condition: how Muxxy checks it, what ends it, and the steps that act on it. |
| `steps.py` | Each step: its label, who may press it, what it may spend, where its run starts, and the route that does it. |
| `stops.py` | The record of each stop, and which stop stands. |
| `decide.py` | `offered(stop, facts)`: pure, no reads. |

The interface has two calls, and both take lists where a page shows many tasks:

- `of(tasks) -> dict[id, Next]`. The stop that stands, its sentence's key, who has the task, and the steps offered in
  order. For a wait it names what is waited for.
- `check(conn, task_id, step, who, seen) -> Checked`. Called inside the transaction that acts. For a step not offered
  now it raises `NotOffered`, an `errors.NotNow` (409). `errors.body` gains `next`, which holds the current steps.

**A press works in three moves.** First, with no lock held, the route reads the one condition the step depends on, which
may call GitHub or a tracker. Then `check` locks the task's row and reads the task and its stops again. If either
changed since the first read (`seen`), it refuses. Then the store writes in that same transaction. No outside call runs
under the lock. The Task API cannot read some conditions, such as a person's model keys, which only the planner can. For
those the press uses the answer the Task Manager saved, with its time.

**`Checked` is the choke point.** `store.requeue`, `drive` and `renew` take a `Checked` where they take an action's name
now, and only `check` makes one. The close after a split needs that split's mark (see A split). The outbound adapters
refuse a plain string in the same way. A `Checked` never crosses HTTP. The planner, the Task Manager, Unstick and the
pages send a step's name, and the Task API makes the `Checked`. The planner's own API passes a `NotOffered` on with its
body, so every page gets the current steps.

These start a task with no `Checked`, and a test names them:

- `create`, `recover` (a run that lost its workflow) and `reopen` (a closed task whose issue was opened again), because
  nothing stopped;
- a `renew` of a plan or document task, by another goal that took the issue in, or of an issue a person removed from the
  goal and added back, because a plan decided it;
- a `renew` by Undo split, because a person asked for the issue to run as one again. It comes once the split's mark is
  lifted (see A split).

`POST /v1/tasks` gains a field that says why it renews: `retake`, `plan`, `other_goal`, `taken_back` or `undo_split`. A
retake is checked as `run_from_start`, and is allowed whenever `run_again` or `run_from_start` is offered. While old and
new code run together, a call without the field is renewed as today. `store.set_status` refuses `queued` from a stopped
status, which it allows today.

What stays where it is:

- `failures.py` keeps `CAUSES` and reads a record into a cause. The run workflow imports it, so the package imports
  `failures` and never the reverse, and imports no store at module level. `lift` leaves `CAUSES` once nothing reads it.
- `rules.py` keeps deciding when Muxxy acts, and whose a running, queued, blocked or parked task is: waits, claims,
  retry timing, outages, a free sandbox. For a stopped task it takes its step from `stop_steps`.
- `planner/first_changes.py` keeps finding or filing the change a task needs first, and `supervisor/first_change.py`
  keeps deciding whether it may. Here that is Muxxy's own step `find_change`.
- `waits.py` keeps every entry that says what ends a wait. Conditions are its fourth place.
- `said.py` keeps every sentence and label.
- `planner/needs.py` stays the one place that says what needs a person. It reads `of`.
- The ledger takes `REMEDY`, `tries_left` and `recorded` from `too_large.py`.

What is deleted, in the pull request that stops using it: `moves.ranked` for stopped tasks, `moves.after_stop`,
`moves.holds`, `moves.taken_at_yolo`, the rest of `too_large.py`, `rules.stronger_for`, `rules._waits_for_work`,
`loop._needs_change`, `failures.stronger_serves`, `failures.goes_on`, `failures.DIAGNOSIS_LIFTS`, the `remedies` lists
in `explain.py`, `actions.after_failure`, `actions.OUTGROWN_BUTTONS`, `auto_split.offers_split`, `aside_api.restart`'s
choice, `unstick_api.STEPS`, `store.RETRYABLE`, and the console's `Remedies.tsx`, `retryLimit` and the fixed buttons of
`TaskNeedAction`.

The name is new because `planner/next_steps.py`, its table and its route already mean what a goal does after it is met.

## What is recorded

### `tasks.stop`

A stop is one row, written in the same transaction as the status it goes with. A write that keeps the task's status adds
none, such as when an approver sends a change back. It updates the newest row's `cause`, `reason_kind`, `reason_facts`,
`reason` and `reads_as`. Otherwise only `reads_as`, when a model settles it, and the columns from `answered_by` down are
written later.

| Column | Holds |
|---|---|
| `id`, `task_id`, `at`, `status` | `failed`, `review_unresolved` or `canceled` |
| `cause`, `reason_kind`, `reason_facts`, `reason` | As the task records them now |
| `reads_as` | The row of the table this stop falls in (see Reading a stop) |
| `error_key` | The cause and its recorded line, with ids, paths and numbers removed. Two stops with one key are the same error. |
| `ended_by`, `ended_who` | For a cancel: `person`, `goal`, `issue_closed`, `switch`, `pull_request` or `muxxy`, and who |
| `runs` | The runs it stopped, a list because attempts can run in parallel: id, tier, model, turns, minutes, spend, base commit |
| `limits` | What each run was allowed: turns, minutes, dollars, disk |
| `words` | The hash of the issue's words this task ran from |
| `work_sha` | The pull request's last commit that changed the work. One that only brings the base in does not count: the workflow knows those (`MergeResult.same_diff`), and sends the last other head with the status. |
| `answered_by`, `answered_who`, `answered_at` | The step that answered it, and who pressed it: `muxxy` or a person |
| `pressed_step`, `pressed_at` | A step a person pressed that starts the task later, such as Edit the issue |
| `splitting_at`, `splitting_id` | When a split of its issue began, and the id of that split |
| `splits_ended` | The ids of the splits that ended on it (part 5) |
| `fixed_at` | When a sysadmin said this error is fixed |

The table names a task, so it goes in `row_rules.BY_TASK`. The migration only adds. Three new Task API routes write the
later columns, and each sends `task_stop_changed` once its write is saved:

- `POST /v1/tasks/{id}/pressed` notes a step a person pressed, as the console opens the tracker, Settings or the page
  that reconnects GitHub. A need that covers several tasks notes it for each. Opening a pull request is never noted.
- `POST /v1/tasks/{id}/splitting` starts, finishes and ends a split, each with the split's id, which the planner gives
  it. A start is refused while the stop has another, however old. Any of them sent again gives its first answer.
- `POST /v1/stops/fixed` takes an `error_key` from a sysadmin.

A task that stopped before the table existed has no row, and `stops.py` builds one from the task's columns. For a
canceled task it reads the last `task_status_changed` event that names a cause. It does the same when the newest row is
older than the task's `status_changed_at`, and logs an error, since a writer was missed.

### Five other additions

- **A cancel says who and why.** `POST /v1/tasks/{id}/cancel` takes `ended_by`. A running task only gets a flag today,
  so `tasks.task` gains nullable `cancel_by` and `cancel_who`, which the stop reads once the run has ended.
- **A canceled run says what it used.** Its turns are not recorded today, and no run records its start or base commit.
  `cleanup_run` returns the turns, `_record_canceled` writes them, and `run_service.run` gains nullable `started_at` and
  `base_sha`. For an older run they come from its `turn_finished`, `run_prompt` and `run_guidance` events, and may be
  missing.
- **The issue's words.** `tasks.task` gains nullable `words`: `copies.words_hash` of the title and body as the tracker
  returned them, with checkbox marks left out. The planner sends it whenever it sends the text. The task's own text
  cannot serve, since `task_text` cuts it and adds to it.
- **Muxxy's own edits.** `issue_link` gains nullable `muxxy_words`. Two tracker calls change an issue's text, `rewrite`
  and `add_section`. Their callers read the issue again after the write and save its hash there. They save it only when
  the words before the write were ones Muxxy knew, so a person's edit just before it still counts. A write whose
  `outbound` context says a person wrote the text saves nothing. Fix with AI is such a write, because a person accepted
  it.
- **Where Muxxy moved an issue.** `issue_link` gains nullable `moved_to`, the tracker status Muxxy last moved it to.
  `set_status` in the tracker's adapter picks that status and answers only yes or no today.

The same activities run in the same order, so no `workflow.patched` is needed. One event is new, and two gain a version
(see How a change reaches a stopped task).

## Reading a stop

`CAUSES` covers a stop recorded with a cause. A failure read from its words has none, and still says what it is. So the
table is keyed on the whole record, in this order:

1. **Its kind, when a person has to decide on the pull request.** These keep today's steps until part 8:
   `held_for_operator`, `improve_held`, `held_for_approval` and `sent_back` (`failures.HELD_KINDS`), `security_refused`
   and `unreviewed`. They have no cause, so without this line each would read as `unknown`.
2. **Its kind, when it stopped after a merge:** the six `merge_checks_*` kinds.
3. its `cause`;
4. else its `permission`: `github_connection`, `model_key`, `github_app`, `github_app_permission`, `sandbox`;
5. else the outside system it names;
6. else a transient failure;
7. else its diagnosis (`said.STOPS`), such as `grant_refused` or `config`;
8. else `unknown`.

Some records need more than their cause:

- One that only the model can settle is `unread` until it has. After an hour it is `unknown`.
- `fix_changed_nothing` from a run that was resolving a conflict reads as `conflict_unresolved`.
- `no_attempt_finished` names parallel attempts that all stopped. The workflow records the cause they share. When they
  differ, it is an outage only if each one was, and otherwise the cause of the attempt that used the most turns.
- `merge_fix_unresolved` is a stop on the fix of a change that already merged. It reads as the cause it records, on the
  fix's own pull request. With none recorded it reads as `check_stopped`. It never offers `start_over`, since the
  issue's work has merged.

## Which stop stands

The task has stopped, so its newest stop is why. There is one exception, a cancel, which says only that someone ended
it.

- **The newest stop stands** when it is not a cancel.
- **When it is a cancel, the stop before it stands,** unless a run since that stop got past it. When that one is a
  cancel too, the one before it is read by the same test.
- **With none left, nothing is in the way.** The task was healthy when it was canceled.

Every run since the stop counts:

| The stop | A run got past it when |
|---|---|
| `too_big` or `issue_text`, with no pull request | It opened one |
| Any other stop with no pull request, such as an outage or a key | It took a turn, and did not stop the same way |
| `findings`, `check_failing`, `conflict`, `fix_unfinished` | A review passed, the checks passed or the conflict cleared at a newer `work_sha` |
| Any other stop on a pull request, such as money or a key | It pushed a fix or gave a review's verdict |
| Any stop | The task was started over after it |

So a solved stop is never brought back. A stop's condition decides which steps are offered. It does not decide whether
the stop stands.

## What was tried

A **streak** is every stop on the same condition since the task last got past it. An outage neither counts in nor breaks
the streak of another condition. In its own row it counts. An edit of the issue starts a new streak for the conditions
that words can change (below). A split ends the task.

- **A change was tried** when a run with it ended on the same condition. It was also tried when that run was canceled
  after using at least as much of what ran out (turns, minutes or dollars) as the run before it. So a person who cancels
  a stronger model after two minutes is offered it again, and one who cancels it at 152 turns is not. When neither is
  known, it counts as tried, because the next step is always there and a wrong button costs a run.
- **A start canceled before it was tried is offered again, first.** Its change still stands, such as a new text or a new
  key.
- **A stronger model** is there to try while the router has a tier above the streak's strongest tried run, within the
  task's `max_tier` and pin. `stronger` and `fix_stronger` are one change.
- **Once** means once in a streak. For a step on a pull request it means once at each `work_sha`, so a set of fixes that
  pushed nothing is not offered again, and neither is one after a commit that only brought the base in.

These are read from the runs, never from which button was pressed.

## Conditions

Each condition answers `holds`, `over` or `unreadable`. "Ends with" is its entry in the registry of waits
(`src/meta_harness/waits.py`): the event that says it may be over, and whose. The Task Manager wakes on that event. Its
timer finds what no event says, such as a merge made outside Muxxy.

A condition is judged against the stop that stands: its base commit, its limits, its time. So a task that starts and
stops the same way is waiting again.

| Condition | Over when | Ends with | Steps that act on it |
|---|---|---|---|
| `nothing` | At once: a one-off | | `run_again`, `review_again`, `ask_again` |
| `system_down` | The system answers again. A status page Muxxy could not read is `unreadable`, never up. | `outside_observed` | `run_again`, `rerun_check` |
| `change_not_merged` | Every issue in the task's `waits_on` closed. Once the planner found no issue that makes the change, the default branch moved past the run's base. | `issue_closed`, of those issues. `pull_request_merged`, in the task's repo. | `find_change`, `run_again`, `review_again`, `edit_issue`, `run_new_text`, `open_goal` |
| `check_limit_low` | The default branch changed a workflow file | `issue_closed`, of the issue that raises the limit. `pull_request_merged`, in the task's repo. | `rerun_check` |
| `too_big` | Only an edit or a split | `task_stop_changed`: new words | `stronger`, `split`, `edit_issue`, `run_new_text` |
| `issue_text` | Only an edit | `task_stop_changed`: new words | `stronger`, `split`, `edit_issue`, `run_new_text` |
| `disk_full` | Disk per run is above the stop's `limits`, or an edit | `config_changed` | `raise_disk`, `edit_issue`, `run_new_text` |
| `no_model_key` | The payer has a key for a provider the task's tier can use | `user_key_set`, by the payer | `add_model_key` |
| `no_github` | The person's connection works | `github_connected`, by that person | `reconnect_github` |
| `app_missing` | The App reaches the repo with the permission the error named | the timer | `install_app` |
| `sandbox_refuses` | A sysadmin says so, or an edit. The refusal is free text, so Muxxy cannot check it. | `task_stop_changed`: fixed, or new words | `allow_in_sandbox`, `setting_fixed`, `edit_issue`, `run_new_text` |
| `not_a_muxxy_dev` | The goal's owner is one | `user_role_changed`, of the owner | `make_muxxy_dev` |
| `setting_wrong`, `muxxy_failed` | A sysadmin says so. Muxxy cannot check every setting an error may name. | `task_stop_changed`: fixed | `setting_fixed` |
| `money_task` | A person gives the task money | a person | `spend_again`, `spend_more`, `split` |
| `money_goal` | The goal has room (below) | `goal_changed`, when its budget changed. The timer finds room that other tasks gave back. | `raise_goal_budget` |
| `findings` | A review passes at the pull request's commit | the timer | `fix_stronger`, `fix_again`, `merge_as_is`, `start_over` |
| `fix_unfinished` | A review passes at a newer commit | the timer | `fix_stronger`, `review_again`, `merge_as_is`, `start_over` |
| `conflict` | The pull request does not conflict | the timer | `resolve_and_merge`, `start_over` |
| `check_failing` | The commit's checks pass | the timer | `rerun_check`, `fix_stronger`, `fix_again`, `merge_as_is` |
| `pull_closed` | The pull request is open | the timer | `reopen_pull_request`, `start_over` |
| `merged` | At once: the work is done | | `end_merged` |

**Words can change** five of these: `too_big`, `issue_text`, `disk_full`, `sandbox_refuses` and `change_not_merged`. An
edit of the issue starts a task that one of them stopped, and no other.

A page never reads GitHub, a tracker or a provider to draw buttons. The Task Manager reads those conditions on its pass
and saves the answers in a new nullable column of the task's standing, canceled tasks included.

**The change a task needs first** is found as today. A run, a fix run or a review can say that the work needs another
change merged first. The planner then finds the open issue that makes it, or files one, once per issue
(`remedies.first_change`), and writes it in `waits_on`. The task waits for that issue and for nothing else, so an
unrelated merge never pays for a run that would stop the same way.

An empty `waits_on` can also mean that the planner has not looked at this stop yet. So the default branch counts only
once the planner has looked and found no issue. Until then the condition holds: while `first_change.due` is true, and
while an open goal has an open issue that the task's own issue or its plan names. Both are today's rules.

For a task a person canceled, the planner finds and files nothing, so `due` is false for it. The sweep still takes a
closed issue off its `waits_on`, which today it does only for a failed or unresolved task. Without that, a wait on an
issue no goal has would never end. A cancel clears the reason from the task's row, so the sweep and `due` read the stop
that stands.

**Room in the goal's budget** is one function, `budget_request.room(goal, need)`. The goal's share for this task must
cover what its next run needs: what its last run of that kind cost, and at least $0.10. `_grant` asks this now, and
admission asks a weaker question, so a task can be started only to be held. Both call the one function.

**Too big** keeps the test of `too_large.py` and drops its need for the status `failed`, so a cancel does not hide it.
The task has no pull request, and one of these is true:

- it stopped on turns or time. It is also of high complexity, or its last run was on the strongest tier it may use, or
  it used more turns than its size allows;
- it is the second stop of its streak on `spend_limit` or `cut_off`.

`sizing_api.outgrown`, `auto_split.splittable` and the Split dialog ask this one test of the stop that stands.

## How a change reaches a stopped task

Muxxy records an event for each change its pages and passes act on, and an event wakes the Task Manager. For a stopped
task three links are missing:

- **It does not hear every change that can help.** A model key, a GitHub connection, a person's role and a goal's budget
  all have events. None of them wakes the Task Manager.
- **It can look at the task and read an old answer.** It keeps each repo's newest commit for 5 minutes
  (`loop.BASE_SECONDS`), and whether a person has a model key for 30 seconds (`user_keys_api.HELD_SECONDS`).
- **It can hear a change and not look at the task.** `waits.py` says a merge ends the wait of a task that needs a change
  no issue makes. `pull_request_merged` does wake the Task Manager. But it names only the task that merged, so
  `loop.reached` leaves the waiting one out, and the timer finds it later. `tests/test_waits.py` checks that an event
  wakes the pass. Nothing checks that the pass then looks at the task.

### One path

1. A change is saved, and its event says what changed: a task, a goal, an issue, a repo or a person.
2. The event wakes the Task Manager. Its turn drops what it kept about that thing, and looks at each stopped task whose
   condition waits on it.
3. It reads the condition, saves the answer, and works out the steps with `decide.offered`.
4. When the condition is over and Muxxy may start the task, it does, through `check`.
5. Otherwise, when the steps differ from the ones it saved last, it records `task_standing`. Every page that shows the
   task, and Needs you, then read `of` again. Today that event is sent only when the task's situation changes.
6. The timer's turn does the same for every stopped task.

For example, a task stopped for want of a model key. Its owner presses Add a model key, which is noted on the stop, and
saves the key in Settings. `user_key_set` names them. The Task Manager looks at the tasks that wait on that person's
key, finds the condition over, and starts them. Nobody goes back to the task to press anything.

### One rule for which tasks an event reaches

A task's standing gains two nullable columns: `condition`, and `about`, the things it waits on. By the condition,
`about` holds:

| Condition | `about` |
|---|---|
| `no_model_key` | The email of whoever pays for the task |
| `no_github` | The email of whoever the goal acts as (`acting.of_task_row`), who may not be the payer |
| `not_a_muxxy_dev` | The email of the goal's owner |
| `change_not_merged` | The issues it waits for, and the repo |
| `check_limit_low` | The issue that raises the limit, and the repo |
| `money_goal` | The goal |

`loop.reached` takes a stopped task in three cases:

- The event names the task or its own issue, whatever the event's type.
- The event names something in `about`, and its type is in the condition's entry.
- The event is `task_status_changed` or `change_found`, and it names an issue in `about` or that issue's task. The first
  says the blocker stopped or started. The second finds a close whose event was lost.

A goal's changed status still reaches every task of that goal, and `base_check_ran` every task in its repo, as today.

So a waiting task's page shows at once that a person canceled the issue it waits for. When that issue's task fails, the
page shows it at the timer's next turn, because `dependency` reads where the other task stood before this turn.

An event that names nothing, such as `config_changed`, reaches every task but an `unread` one, as today: each look at
that one asks a model, so only the timer looks again.

This replaces the code in `reached` that handles one kind of wait by itself, and `left_to_timer` for the other stopped
tasks. A new condition is a row in the table and an entry in `waits.py`, with no code in the Task Manager. `nothing` and
`merged` are over at once. They are no wait, so they have no entry.

### What changes in the events

| Event | Change |
|---|---|
| `task_stop_changed` | New. It names the task and its stop, and says `what`: `pressed`, `splitting`, `split_ended`, `fixed`, `new_words` or `waits`, when a stopped task's `waits_on` changed. That write sends nothing today. It changes `task` and `needs`. |
| `user_key_set`, `github_connected`, `user_role_changed` | Each wakes the Task Manager. `passes.Woken` gains `people`: who did it, for an event whose `CHANGES` names a kind in `types.OWN`, and the payload's `email` for a role. Without it such an event names nothing, and one new key would make the Task Manager read every open task. `user_keys_api` forgets what it kept of that person before it sends `user_key_set`. Today it does so later, and not at all when the gateway fails. |
| `goal_changed` | It wakes the Task Manager for a changed budget too. Today it does only for a changed status (`wakes.status_changed`). |
| `pull_request_merged` | Version 2 names the repo. `reached` takes a repo's every task only for `base_check_ran`, so a merge reaches just the tasks that wait for one. The turn reads that repo's newest commit again. |
| `pull_request_closed`, `issue_added`, `issue_dropped`, `issue_split`, `issue_split_undone` | Each wakes the Task Manager for the one task or issue it names, since a rule under Before any step reads it. A goal that takes an issue sends `issue_added`. `issue_joined` comes only once it makes the task. |
| `kill_switch_changed` | It wakes the Task Manager, except as a drain starts. |
| `task_stopped` | Version 2 says who has the first step, the owner or a sysadmin (see Muxxy's own failures). When the task has a row in `tasks.stop`, the event's id comes from that row, so the stop is told once. A blocked or ready task has none and keeps an id of its own. |

**The stop's own columns are announced.** `announced.FIELDS` gains `pressed_step`, `splitting_at` and `fixed_at` of
`tasks.stop`, with `task_stop_changed` and the functions that write them. The row and its answer are written with a
status, which `task_status_changed` tells. The watch reads the newest stop of each stopped task in an open goal. Today
it stops reading a task that failed or was canceled, so a later change to one that sent no event is never found.

The watch matches a row to its event by the row's name, and knows only tasks, goals and issues. So a stop's row goes by
the stop's own id, and `_said` reads that id from the event. By the task's id, each new stop would look like a press
that was taken back. `_read` keeps the stops it read for the next reading, and `_report` names the stop's task, so
`change_found` reaches it.

**An event says where to look, never what to do.** Each turn reads the records again. A lost event costs a wait for the
timer's next turn, about a minute. One sent twice starts nothing twice, since `check` locks the row and the stop is
answered. The caps below hold however a turn began.

## Steps

A run starts from one of three places: **the work** the last run left, **the pull request**, or **the base**. The step
says which, where `failures.goes_on` guesses it from the status today.

| Step | Label | What it changes | Starts from | Uses |
|---|---|---|---|---|
| `run_again` | Run again | Nothing: what stopped it is over | The work, or the pull request. For `needs_work` with no pull request the base, since the old work lacks the change that merged. | `requeue` retry |
| `run_from_start` | Run again from the start | Sets the last run's work aside | The base | `requeue` retry |
| `stronger` | Run on a stronger model | The tier | The base | `requeue`, `complexity: high` |
| `split` | Split into smaller issues | The issue | No run of this task | the Split dialog |
| `edit_issue` | Edit the issue | The issue's words | The base, once they change | the tracker's page, then `run_new_text` |
| `run_new_text` | Run again with the new text | The issue's words, already changed | The base | `requeue` retry |
| `spend_again` | Run again with another $25 | The count of what it spent | The work, or the pull request | `requeue` |
| `spend_more` | Run again with up to $50 | The task's limit: twice what it was, up to the task ceiling. Not offered at the ceiling. | The work, or the pull request | `requeue`, `max_usd` |
| `open_goal` | Open the goal | What holds the issue this one waits for: set aside, in no open goal, or waiting for this one | No run by itself | the goal's page |
| `raise_goal_budget` | Raise the goal's budget | The goal's budget | No run by itself | the goal's budget form |
| `add_model_key`, `reconnect_github`, `install_app` | As today | What only that person can give | No run by itself | Settings, GitHub |
| `allow_in_sandbox`, `raise_disk`, `make_muxxy_dev` | Allow it in the sandbox, Raise Disk per run, Make the owner a Muxxy dev | A sysadmin's setting | No run by itself | its settings page |
| `setting_fixed` | It's fixed, run it again | A sysadmin says so, for every task with the same `error_key` | The work, or the pull request | `requeue` for each |
| `fix_stronger` | Fix it with a stronger model | The model that fixes | The pull request | `requeue`, `complexity: high` |
| `fix_again` | Try another set of fixes | A new set of fix rounds | The pull request | `requeue` retry |
| `review_again` | Review it again | The review run | The pull request | `requeue` retry |
| `rerun_check` | Run the check again | The check's run | The pull request | `requeue` retry |
| `ask_again` | Ask for approval again | The approval's day | The work | `requeue` retry |
| `find_change` | None: Muxxy's own | The issue the task waits for | No run of this task | `first_changes.look` |
| `end_merged` | None: Muxxy's own | The task ends as merged | No run | `closed` |
| `resolve_and_merge`, `merge`, `merge_as_is`, `open_pull_request`, `reopen_pull_request`, `start_over` | As today | As today | The pull request, or the base for `start_over` | as today |
| `cancel` | Cancel the task | Ends the work. Never counted as a fix. | No run | as today |

The table names the route a person's press takes. Muxxy's own steps go through `drive`, which keeps the count of what
the task spent and adds one to its sends. On a failed task `drive` sends `retry`. On a parked one it sends `review`, for
`resolve_and_merge` too, and `merge` only when a review passed at that commit and the goal merges by itself. `requeue`
starts both counts from nothing, so Muxxy uses it only for a start that a person's earlier press asked for.

The amounts in a label are the task's own, sent in a `_usd` field, so `owners.drop_spend` hides them from people who may
not see them. The word Retry goes: a button says what it does.

`setting_fixed` uses `requeue` because `drive` refuses a fourth send, and keeps a guessed spend. It leaves out tasks a
person canceled and tasks of goals that are not running.

**The API's `POST /v1/tasks/{id}/retry` stays.** It gains an optional `step`, which every page and service sends. For a
caller that sends none, it picks the step from the rest of the body. `complexity: high` is `stronger`, or `fix_stronger`
with a pull request. A `max_usd` over the task's limit is `spend_more` with that amount as the new limit, never more.
With neither, it is the first offered step that is a plain retry today: the same model, within the task's limit, on the
pull request the task has. So it never costs more than the caller knows, and never starts over, merges or closes
anything: those need their own `step`. When there is none, it answers 409 with the steps that are offered.

**Muxxy's caps.** Its own steps share the 3 sends of `MAX_DRIVES` and the task policy's caps, as today. `start_over` has
only the policy's cap, and starts the count again. A start because a condition is over is not one of the 3, as one after
an outage is not today. Two rules bound it:

- If the task stops the same way and the condition still reads `over`, Muxxy read it wrong, and the stop goes to
  `muxxy_failed`. If it reads `holds`, the row starts again: the wait goes on, or the person's step is offered. This
  leaves out `nothing` and `system_down`, which keep the tries in their rows, and `change_not_merged`, which goes on to
  its person's steps: a busy branch moves during any run, and an issue can close without the change.
- After 5 such starts since a person last pressed a step, Muxxy stops starting it and offers `run_again`.

## The table

Each row lists every reading that shares its condition and steps. Muxxy's own steps run at the levels of autonomy that
allow them today. A person's steps are in order, best first. Each list ends where it says: nothing is added after it.

"Back to its review" in the last column means `merge` when a review passed at the pull request's current commit and the
goal merges by itself, and `review_again` otherwise.

| Reading | Condition | Muxxy's own steps | A person's steps, in order | When it is over |
|---|---|---|---|---|
| `WorkerShutdown`, `TimeoutError`, `PlannerUnavailable`, `BudgetUnavailable`, `sandbox_broke`; a transient failure read from words | `nothing` | `run_again`, with today's tries and waits | Once those are used, off, or too old: `run_again` once, then `muxxy_failed` | |
| `SandboxUnavailable`, `HarnessUnavailable`, `ServiceLost`, `harness_error`, `server_shutdown`, `GatewayUnavailable`, `model_error`, `every_candidate_failed`, `no_attempt_finished`; any other outside system | `system_down` | Wait. With no outage seen, `run_again` with today's tries and waits. | While it is down, none, and the page names it. Once it is up and those are used: `run_again` once, then `muxxy_failed` | Muxxy: `run_again` |
| `checks_stopped_outside` | `system_down` (GitHub Actions) | Wait | While it is down, none. Then `rerun_check` once, `open_pull_request` | Muxxy: `rerun_check` |
| `needs_work`, from a run, a fix run or a review | `change_not_merged` | `find_change` once, then wait | While an issue makes the change, none. When nothing will close that issue (`rules.IN_THE_WAY`), a link to the first step of that issue's own stopped task. When there is no such task, or it has no step, today's sentence and `open_goal`. With no issue, after a day or with no tries left: `edit_issue`, then `run_again` labeled "The change it needs is merged, run it again" | Muxxy: `run_again`, or with a pull request `review_again`, which brings the base in first |
| `check_limit_low` | `check_limit_low` | Wait | None on the task. The repo's one need raises the limit, as today. | Muxxy: `rerun_check` |
| `check_limit_unknown`, `check_stopped`, `merge_refused_check_stopped` | `check_failing` | `rerun_check` | `rerun_check` once, `merge_as_is` when its review passed, `open_pull_request` | Muxxy: back to its review |
| `max_turns`, `turn_limit`, `max_minutes`, `time_limit`; diagnosis `limit`; no pull request | `too_big` | `stronger`, then `split` | `stronger` when there is one to try and the run was within its size's turns; else `split`, `edit_issue` | An edit starts it |
| The same, on a run that fixes an open pull request | `fix_unfinished` | `fix_stronger` | `fix_stronger` when there is one to try, `open_pull_request`, `merge_as_is` when a review left findings, `start_over` | Muxxy: back to its review |
| `cut_off` | `issue_text`, or `too_big` | None | `stronger` when there is one to try, `split` when it is `too_big`, `edit_issue` | An edit starts it |
| `nothing_changed`; diagnosis `no_change` | `issue_text` | `stronger` | `stronger` when there is one to try, else `edit_issue` | An edit starts it |
| `workflow_change_insecure` | `issue_text` | `stronger` | `stronger` when there is one to try, else `edit_issue` | An edit starts it |
| `DiskLimit` | `disk_full` | None | `edit_issue`; a sysadmin's `raise_disk` | Muxxy: `run_again` |
| `NoModelKey`; permission `model_key` | `no_model_key` | None | `add_model_key` | Muxxy: `run_again` |
| Permission `github_connection` | `no_github` | None | `reconnect_github` | Muxxy: `run_again` |
| `GrantMissing`, `RepoNotInstalled`; permissions `github_app`, `github_app_permission` | `app_missing` | None | A sysadmin's: `install_app` | Muxxy: `run_again` |
| `sandbox_blocked`; permission `sandbox` | `sandbox_refuses` | None | `edit_issue`; a sysadmin's `allow_in_sandbox`, then `setting_fixed` | An edit starts it |
| `HarnessConfigError`, `ImageMissing`; diagnoses `config`, `grant_refused` | `setting_wrong` | None | A sysadmin's: the setting's page when the error names one, `setting_fixed` | The press starts it |
| `NotAMuxxyDev`; diagnosis `not_held` | `not_a_muxxy_dev` | None | A sysadmin's: `make_muxxy_dev` | Muxxy: `run_again` |
| `spend_limit`, `spend_limit_used`, `fix_spend_used`; diagnosis `spend_limit` | `money_task` | None | `spend_again` once, `split` when it is `too_big`, `spend_more`, `open_pull_request` when there is one | The press starts it |
| `run_cleanup_failed` | `money_task` | None | `spend_again` once, then `muxxy_failed` | The press starts it |
| `goal_budget_ended` | `money_goal` | None | `raise_goal_budget` | Muxxy: `run_again` |
| `fix_rounds_used`, `fix_changed_nothing`, `insecure_no_round`; diagnosis `fix_rounds` | `findings` | `fix_stronger`, then `start_over` where today's rules allow it | `fix_stronger` when there is one to try, `fix_again` once, `merge_as_is`, `open_pull_request`, `start_over` | Muxxy: back to its review |
| `checks_still_fail` | `check_failing` | `fix_stronger` | `fix_stronger` when there is one to try, `open_pull_request`, `rerun_check` once, `merge_as_is` | Muxxy: back to its review |
| `conflict_unresolved`, `clean_conflict_no_round`; diagnosis `clean_conflict` | `conflict` | `resolve_and_merge`, then `start_over` for `conflict_unresolved` | `resolve_and_merge` once, `open_pull_request`, `start_over` | Muxxy: back to its review |
| `pull_left_closed` | `pull_closed` | None | `reopen_pull_request`, `start_over` | Muxxy: `rerun_check` |
| `reviewer_limit`, `reviewer_disk_limit`, `reviewer_cut_off`, `reviewer_no_verdict`; diagnosis `no_verdict` | `nothing` | `review_again`, with today's tries and waits | `review_again` once, `open_pull_request` | |
| The same, with no pull request: the security review of a change to a workflow file | `nothing` | `run_again`, with today's tries and waits | `run_again` once, then `muxxy_failed` | |
| `workflow_change_not_approved` | `nothing` | None | `ask_again` | |
| `merge_checks_pending`, `merge_checks_no_output`, `merge_checks_fix_nothing`, `merge_checks_rounds_used`, `merge_checks_spend_used`, `merge_checks_fix_unfinished` | `merged` | `end_merged` | None on the task. The default branch's own repair has the failure (below). | |
| `unknown`; diagnosis `grant_spend_limit` | `nothing` | None | `run_again` once, then `muxxy_failed` | |
| `muxxy_failed` | `muxxy_failed` | None | None for the owner. A sysadmin's: `setting_fixed`. | The press starts it |

`muxxy_failed` is no recorded cause: it is where a row sends a task once its list is used. The diagnoses `model` and
`infrastructure` read as the outage row.

**After a merge.** The six `merge_checks_*` kinds stop once the pull request has merged. The issue's work is done, and
the failure belongs to the default branch. `end_merged` first calls `base_repair.look` for the repo, which runs failed
checks on the branch's newest commit again. Then it closes the task as merged. From an active goal's sweep,
`planner/base_fix.py` starts one fix task or asks once. Without that call nobody would look at a commit whose checks
never finished, until another task did.

### Before any step

`decide.py` applies these to every row. When two of them name a first step, the earlier one wins. The goal's room is
decided last, since it depends on which step came first.

**The goal**

- **The task's issue left it** (`membership.gone`). No steps, whatever the goal's status. `gone` reads which goal has
  the issue as `store.HOLDS`. Today it reads as the person asking, whom the row rules keep from another person's goal.
  When another goal has the issue now, the page links to that goal, or says "another person's goal" to someone who may
  not see it. Otherwise it says the issue was removed. A run from here would work on an issue this goal no longer
  decides about.
- **It was canceled.** No steps. The page says to reopen the goal.
- **It was met.** An issue it set aside keeps its steps. Pressing one reopens the goal in the same action, as
  `aside_api` does today, and takes the issue back.
- **It is paused, stalled, planning or reviewing.** Steps that start a run are left out, and the page names the goal's
  own step. Split, Edit the issue and a sysadmin's settings stay.
- **It has no room for the first step's run** (decided last). The steps that start a run are left out.
  `raise_goal_budget` takes their place when the goal is below the most a goal may spend (`max_goal_usd`). At that
  ceiling the page says so, and a sysadmin gets the setting's page. When the first step starts no run, it stays first,
  and the page adds one line on what the goal has left.

**The system**

- **The kill switch is on, or a system a run needs is down.** No step that starts a run. The page says why. A drain
  for a deploy or a resize of the VM is not the switch. A press then queues the task, and it starts once the drain ends.

**The issue and its pull request**

- **The issue is split, or being split.** No steps. Its card offers Undo split when that applies (see A split).
- **The pull request merged.** `end_merged`.
- **A person closed the pull request.** `start_over`, when the task may start over.
- **A security finding stands.** No `merge` and no `merge_as_is`. Such a stop is over only when a security review
  passes. A code review can have passed at the same commit, because the security review runs after it.
- **A review passed at the current commit.** `merge` comes first. It does not when a conflict, a failing check or
  missing GitHub access still stands: then the row decides.
- **Someone pushed since the stop.** `review_again` comes first, unless a missing key, setting or connection still
  stands.
- **A pull request is open.** `stronger` becomes `fix_stronger`, and `split` is left out. `edit_issue` gives way to
  `open_pull_request` and `start_over`, since a run after an edit would go on at its review with the old change.
- **The task is failed or canceled.** Its pull request cannot be merged from there, since `store.MERGEABLE` is `ready`
  and `review_unresolved`. `run_again` stands in for `merge` and takes it back to its review. `merge_as_is` is left out.

The Task Manager reads the pull request of every stopped task that has one. Today it skips most failed ones.

**The step and the person**

- **The step cannot apply.** `split` and `edit_issue` need an open issue in a goal the sweep reads. `start_over` needs a
  pull request Muxxy opened. A review-only task is never merged.
- **The step is not this person's.** They see who has it, and no button.
- **No step is left, and nobody else has it.** The page says "Start a new task with a smaller or clearer request", and
  offers Cancel. This happens to a task with no issue.
- **What stopped it is over.** The table's last column applies. At Ask, or after a person's cancel, Muxxy starts the
  task only when a press asked for it. Otherwise it offers the start as a step.

**A press asks for a start** when it is noted on the newest stop. So a cancel after a press withdraws it, and Cancel on
a canceled task that waits on a press does the same. A sysadmin's press does not start a task that a person canceled.

### What VL-16755 gets

Its newest stop is a person's cancel, so the stop before it is read: `max_turns`, at 81 turns, answered by Muxxy with
`stronger`. The canceled run opened no pull request, so it did not get past that stop, which stands. It used 152 turns,
more than 81, on the strongest tier, so the stronger model was tried. The task is too big by the test.

The page says "The task ran out of turns, and a stronger model did not finish it either." It offers **Split into smaller
issues**, then **Edit the issue**. Neither starts a run of this task. The goal has $2.14 of its $100 left, which is the
most a goal may spend by default. So one line says the smaller issues wait until the goal has more, and that a sysadmin
can raise that limit.

## Canceled by a person

A person who cancels a task has decided. Muxxy does not start it again unless they press a step.

- **The goal goes on without the issue, at every level of autonomy.** Set aside does this today for Assertive and YOLO
  (`planner/aside.py`). `aside.why` gains one case: a task a person canceled, with no step pressed since. It is tested
  once the issue is known to be open, in the goal and not split, and before the goal's level. `sweep._note_set_aside`
  runs for such a goal too, where it returns early today for a goal that asks. It asks nothing. The card and the task's
  page keep the steps of the stop that stands. The goal can be met without it. A goal with every issue set aside and
  none done still asks its owner once, as today (`nothing_done`).
- **An issue that depends on it** cannot start. Today it says it is waiting for that one to close, and nobody is told
  unless the canceled one's pull request is open. `loop.dependency` counts a person's cancel as `stuck`, one of the four
  in `rules.IN_THE_WAY`. That covers a blocked task and one that needs the canceled one's change first. The waiting
  issue names the canceled one and links to its first step. An issue in no open goal can have a stopped task with steps
  too, as one its goal set aside before it was met, and then the page links to it the same way. The rest have no stopped
  task whose step could help: an issue set aside before it had a task, one no goal has, and two that wait on each other.
  They keep today's sentence and offer Open the goal.
- **A healthy run that was canceled** offers `run_again`, from the work it left, then `run_from_start`. Muxxy keeps a
  canceled run's folder for 2 days by default (`closed_run_days`). After that, only `run_from_start` is offered.
- **One canceled before it ran** offers the same step labeled Run it. `requeue` then sends it to `blocked` when it has a
  `depends_on`, as `renew` does, and the next sweep frees it if those are closed.
- **A healthy one with an open pull request** asks today whether to merge or close it. It now offers `run_again`, back
  through its review, and `open_pull_request`, and asks nothing.
- **One a sysadmin has** (`muxxy_failed`, `setting_wrong`) says so, and offers `run_again` once `fixed_at` is set.
- **One being split** cannot be canceled. Its page offers Undo split.
- **`sweep._retake` starts again** only a task that its goal's cancel, its issue's close or Muxxy itself ended. It still
  skips a task the kill switch stopped, one whose pull request a person closed, and a document's fix.

This changes what a cancel means in a goal that lists its issues by label, where Muxxy restarted the work until now. It
did so because an open issue with no task kept its goal from being met. Setting the issue aside answers that.

## The issue is edited

`edit_issue` is one press. It opens the issue, and it notes the press on the stop. Once the issue's words change, the
task starts with the new text.

**Every start runs the issue as it is now.** One function of the planner's, `refresh(task)`, sees to it, for a task the
sweep's intake made from an issue. A plan, and a document's fix, have instructions of their own that no tracker holds,
so `refresh` leaves their text alone. It reads the issue and does three things:

1. It builds the task's title, text, checks, paths and `depends_on` with the function that made the task at first. Today
   that is code inside the sweep's intake, and it moves out so both call it. It adds what the tracker does not hold: the
   parts an undone split had finished (`splits.with_done_parts`), and the dependencies the plan added or a person waived
   (`store.waits_of`). When a field differs from the task's in any character, it writes the new one to the task, through
   a new route, and `depends_on` to the issue's link too, since the sweep frees a blocked task by the link's. It leaves
   the size, the spend limit and the tier as they are, since a step may have set them.
2. It compares the issue's words with the task's `words`. That says only whether a person changed what the issue asks
   for. The hash leaves out marks, so a path that gained a slash is written and does not start the task by itself.
3. It makes the checks a restart needs (below), and answers that the task may start, waits as `blocked`, or is held and
   why.

Each of these calls it, and does what it answers:

- the sweep, for every stopped or blocked task in every kind of goal, and before it frees a blocked one. So an edit
  that takes out the last dependency frees the task, which `_release_unblocked` skips today. `_take_in_added` skips an
  issue with a task today;
- a press that starts a run, through the Task API, before the lock;
- the Task Manager, before a start of its own;
- the scheduler, for a queued task that was sent back to the queue, whether or not a run of it began, once nothing else
  holds it and before it locks the task's areas. So an edit made while the task waits for a sandbox counts too, and the
  areas are the new ones.

When the tracker does not answer, the press is refused, as for any system a run needs (see Before any step), and a
queued task waits.

So a stronger model, a start over or a key that arrives later all run the new words, where today they run the old ones.
The stop keeps the hash of the words its run had, which is how `decide.py` knows of the edit. The route sends
`task_stop_changed`, so the page shows the new first step.

No tracker tells Muxxy of an edit. The sweep finds it at the goal's next turn: the timer's, within about two minutes, or
an earlier one that something else in the goal woke.

Words equal to `muxxy_words` are Muxxy's own edit. They are written to the task, and start nothing. A task with no
`words`, from before the column, takes the issue's words as they are at its first look. An outsider's edit is held to be
read, as now, and is not written until someone has read it.

Then the edit starts the task, or changes its first step:

| The task | An edit |
|---|---|
| Failed, on a condition that words can change | Starts it, whether or not the edit came from Muxxy's button |
| Canceled by a person, or in a goal at Ask | Starts it only after a press asked for it. Otherwise the first step becomes Run again with the new text. |
| Edited 3 times since a person last pressed a step | Starts nothing. The first step becomes Run again with the new text. |
| Has an open pull request | Starts nothing |
| Stopped on anything else, such as a missing key | Starts nothing |

A start that no press asked for goes through `drive`, so it keeps the count of what the task has spent, and the task's
spend limit bounds it too. One that a press asked for starts that count from zero.

**The checks a restart needs,** made in `refresh`:

- the goal's access lets it change the workflow files it names;
- the issues it depends on are closed, or it waits as `blocked`;
- the issue is in its project's pick-up status, or still in `moved_to`. Muxxy moves an issue to In Progress when its
  task starts and leaves it there when the task fails, so the pick-up status alone would hold almost every edit. An
  issue a person moved anywhere else is held, never started. `ready.waits` skips an issue with a task today, and gains a
  way to ask. With no `moved_to`, from before the column, any status in the tracker's in-progress category passes.

## A split

A split replaces one issue with smaller ones. Today its state is one list on the issue's link, `split_into`, written as
each part is filed. So nothing knows how many parts were meant, and a planner that is killed leaves the split half done.
A goal's intake does better (`taking_in.py`): it makes every part ready, keeps them, and goes on after a restart. Every
split of an issue now works that way, through one home, `planner/splitting.py`.

**It is saved first.** A new table, `planner.split`, holds one row for each split: its id, the issue, the goal, who
asked, its state, and the original's task with what it looked like then (`checked.Seen`), when it has one. For each part
it keeps the title, the text, the sizing, the filing key, when the tracker was last asked for it, its issue, whether
that issue reached its pick-up status, and what an undo decided about it. It also keeps the tracker's last answer, when
a part was last filed, and why the split ended. The table goes in `row_rules.py`. An issue has at most one split in
`filing`, `done` or `undoing`. `split_into` stays as what other code reads, written from the row in the same
transaction.

| State | Means |
|---|---|
| `filing` | Its parts are being filed. |
| `done` | Every part has its issue, and the original's task is closed. |
| `undoing` | Its parts are being taken back. |
| `undone` | The original runs as one issue again. |
| `ended` | It stopped before every part was filed. |

**One worker does the rest.** A new pass of the planner takes each split in `filing` or `undoing`. The Split and Undo
split routes, `auto_split` and the intake only save the row and wake the pass. Passes, and routes that change something,
run only in the planner that leads, and in a deploy the next one leads once everything the last one started has ended
(`passes.resign`). So nothing has to be claimed or handed over. The pass holds the goal's lock (`goal_lock`) for one
part at a time, as a sweep and a cancel of the goal do, and reads the row again under it. It goes on from what the row
says is missing, so each step can run twice.

### Filing the parts

1. The issue builder makes every part ready before anything is saved: completed, sized and through the writing pass. One
   part that is still too large refuses the whole split. The intake keeps each part it paid for, as today. A person's
   parts are made ready together while they wait, and are paid for again if that is cut short.
2. One transaction saves the row, sets `split_into` to an empty list, and clears `set_aside` and `run_anyway`. It locks
   the goal and the link and asks what `claim_split` asks today. The issue is open, the goal's, not split and not left
   for a person. A press needs it still held with no task, or still with the task that was read. The intake needs only
   that it has no task. It refuses when the goal has ended. From here the sweep makes no task of the original.
3. The pass marks the original's task: `start` on `POST /v1/tasks/{id}/splitting`, with the split's id and the task as
   it was seen. A start sent again with that id gives the first answer. When the task changed since, by a start or by a
   person's cancel, the start is refused and the split ends.
4. It files each part that has no issue, in order, with the builder's own code for a part that is ready
   (`issue_builder._write_parts`). That code names the earlier parts and signs the issue. It sizes nothing again, and
   the text goes out as composed, since it had its writing pass. Today that pass is paid for again at each try. As soon
   as the issue exists, one transaction saves it on the row, in `split_into` and as a link of the goal, with or without
   a label.
5. Once every part has its issue, `finish` on the same route closes the task with the reason `split`, answers the stop
   and lifts the mark, in one write. The mark with this id is what allows it, since no step is offered during a split.
   Sent again, it gives the first answer. `TRANSITIONS` does not change, so nothing else closes a canceled task.
6. Once each part has also reached its pick-up status, `issue_split` goes out with an id made from the split's, the
   original gets its comment as today, and the split is `done`. A planner that stops between the comment and that write
   posts the comment twice, which we accept.

An issue held before it had a task skips steps 3 and 5.

**Muxxy's own try is counted once,** in the transaction that moves its split out of `filing`, whether it is `done` or
`ended`. A paid try that fails before the row is saved is counted as today. A refusal that was not counted would have
`auto_split` pay for new drafts at every sweep.

**A part starts only from its pick-up status.** Until the row says that the part reached it, the sweep starts no task
for the part, and the pass tries the move at each turn. A part that a person closed, or whose tracker has no statuses,
needs no move. A refused move also goes on the list of issues whose move failed, as today, and that list asks a person
(`filings.unmoved`).

**Nothing else moves a marked task.** Under its lock, the store refuses every start, cancel and new status. It refuses
every submit of its issue too, whatever `renews` says and also with none. Only `finish` and `end` with the split's id
lift the mark. Both add the id to a list on the newest stop, a new nullable column, `splits_ended`, also when there was
no mark to lift. A start whose id is there is refused, so one that arrives late marks nothing. A split leaves `filing`
or `undoing` only once the Task API has answered.

**An answer that was lost.** Just before it asks the tracker for a part, the pass writes the time on the row. That write
succeeds only when the row is as the pass read it, so a planner that lost its lead with its database connection cannot
ask beside the next one. When the tracker says no, the time is cleared. A part with a time and no issue may exist. The
pass then looks for its filing mark among the repo's issues made since that time, open and closed, with a new read of
the tracker and whatever their labels. Each adapter gains that read. A part that is not found is looked for again at
each turn, and asked for again only once 10 minutes have passed, because a tracker's search can lag. One that a person
closed meanwhile is found and not made again. `filings.once` does not change. A part's key holds the split's id, so a
later split never takes an earlier one's issues. A second copy is still possible when a search lags for longer, or when
somebody takes the mark out of the text in those minutes. No tracker we use can rule that out.

**A part the tracker refuses.** When it refuses the first one, the split ends, `split_into` is cleared, `run_anyway` is
as it was, and the steps come back. Later on, the split stays in `filing`, the parts already filed go on, and the pass
tries again at each turn. It does so for a tracker that does not answer too, whichever part it is. When no part was
filed for 15 minutes, `planner/actions.py` asks the goal's owner. The need names the part and what the tracker said, and
offers Undo split, or says which part at work to wait for.

**What stops a split early:**

- **The goal ended,** canceled or completed by hand. The split waits as it is and goes on when the goal is reopened. The
  goal's cancel leaves out the marked task, which has stopped anyway, and closes no part of the split, so that a reopen
  can go on with them.
- **Another goal takes the original** from one that had ended. It is refused while a part has a task that has not ended.
  Otherwise the split ends and the new goal starts afresh. The parts that are not done leave the old goal with the
  original, so a reopen of that goal starts none of them.
- **A person closed the original** in its tracker. The split ends and the parts so far go on. The sweep records the
  close and leaves the task to the pass, which lifts the mark and then cancels it as it would for any closed issue. The
  page names the parts never made.

A goal that is paused, stalled, planning or reviewing still gets the rest of its parts, and starts them when it goes on.
While a split is in `filing` or `undoing`, the original cannot be removed from its goal. An edit of the original's text
then changes no part.

### Undo split

The press is refused while a part is at work, as today, and while a part that is not done also replaces another issue,
as a plan can have it. It is offered when a part is missing even if the others are done, and also when the split closed
the original's task. Both are refused today. It sets `undoing` under the goal's lock. From then on no part is filed, the
sweep starts none of them, and `refresh` holds every other start of one. The pass goes in this order:

1. It looks for a part whose answer was lost, as above, so that one is taken back too. One not found in 10 minutes was
   never made.
2. It cancels the task of each part that is not done, and waits for each to end. It finds that task among the goal's by
   the issue's ref, since a link may lack one whose answer was lost. A part can start just before the press, and a
   running task ends only once its run has stopped. Today the original is let go at once and can run beside it.
3. It writes on the row what becomes of each part: taken back, or done when its work was finished. A planner that stops
   after this goes on from what is written. Read again later, a part that Muxxy itself closed would look done, and the
   original would be told to leave that work alone.
4. It closes each part it takes back in its tracker, with the comment, and the part leaves the goal. A refusal is kept
   on the row, and the card says to close that issue by hand.
5. It lifts the mark with `end`.
6. It reads the parts' tasks once more, and goes back to step 2 when one started. Then one transaction makes the split
   `undone` and lets the original go, as `undo_split._record` does today. `split_undone` gets the parts that are done,
   added to those of an earlier undo.

The sweep then submits the original with `renews: undo_split` and the split's id. The Task API makes the task over for
it once. A closed task needs the reason `split` and the id in its newest stop's `splits_ended`. A stopped one needs a
stop with that id that nothing has answered, and no cancel by a person since. The start answers them all. Any other
submit gets the task as it stands. So a submit sent twice never starts over what failed or was canceled since.
`split_undone` then serves only the task's text. The comment has words for taking back no part, where `splits._names`
fails today.

A part that was split itself is not done because its own split closed its task. `part_stands` asks for its split first.

### What reads a split

**An issue is not done while a part of it is missing.** `store.links` brings each link the row of its newest split.
`splits.missing(link)` is true when that split is in `filing` or `undoing`. It is true too when the split `ended` with
some parts filed and others not, and the original is open, as when a person closed the original and opened it again.
`replaced_done`, `settled`, `covered.is_covered`, `aside.why` and `health/verifying.py` ask it. `issues_done` asks
before it leaves out what the goal goes on without. `sweep._complete` asks again under the goal's row lock, which step 2
of filing takes too, so no goal is met as a split begins.

**A part that a person removed from the goal** is one the goal goes on without, so `settled` counts it. Today such a
goal never ends by itself. The original is not closed as done, since part of its work was not. When every part was
removed, the original counts as set aside, so a goal with nothing else done asks its owner (`nothing_done`).

**A task that a split closed is not finished work.** `tracker_progress.py` tells the tracker nothing for a closed task
whose issue was split, which also covers one that older code closed with no reason. Today any closed task marks its
issue Done and says a pull request merged. Only `splits.close_done` closes the original, once every part is done.

**The page.** While a part is missing, `splits.view` says the original is not replaced yet, so it keeps its card and can
take a need. Each issue's row gains `split_state`: the state, each part's title and issue, the tracker's last answer and
why it ended. `SplitNote.tsx` shows how many parts are filed, a refused part with its reason, and the parts never made.
A new event, `split_changed`, tells the pages of a new state or answer. The two routes answer before the pass has done
its work, with the issue's row and the fields a page from before reads: `created`, and `taken_back`, `done` and
`errors`. Which stopped tasks offer Split does not change here: a canceled one gets it with part 7.

**Splits from before.** A split with no row is complete as its list has it, and reads as today. When the planner takes
the lead, before any other work, it does two things once. It makes a row of each split the intake had begun, from the
parts the intake kept, and `taking_in.finish` goes. And it lets go of each empty list with no such parts, a claim whose
planner was killed. Today such an issue stays stuck.

Two splits stay as they are. A plan that splits an issue replaces it with the plan's own tasks, and the approval files
those. The issue builder splits a draft too large to file, and that draft has no issue and no task.

## Muxxy's own failures

A stop that reaches `muxxy_failed` is a defect in Muxxy or a failure it cannot read. Asking the goal's owner to press
Run again gives them work that is not theirs.

- The Task Manager logs one error for each `error_key`, with the cause in the log's template, so System health lists
  each cause as its own problem. Its mark is `defect`, or `outside` for the outage row. `supervisor/stops.py` says today
  that a stop is never an error. That comment and the design change to say this is the one that is.
- The owner's page says "Muxxy could not finish this, and a sysadmin has it." It offers only Cancel.
- A sysadmin gets one need for each `error_key`. It names every task stopped on it and the recorded line, and offers
  It's fixed, run it again. The press sets `fixed_at` on each of those stops and starts the tasks no person canceled. If
  one then stops the same way, the need returns and says so.
- **A sysadmin is told once.** Today `task_stopped` puts every stop in another user's goal in each sysadmin's Inbox.
  When a sysadmin has the first step, as here or for a setting, the need tells them, and `informs._task_stopped` leaves
  that stop out. A stop whose first step is the owner's stays in the Inbox.
- An `unknown` that arrives here is how a missing row is found.

## Error cases

| Case | What happens |
|---|---|
| The cause cannot be read, because the event service or the model that reads failures does not answer | It is `unread`. No step that starts a run is offered, and the page says what could not be read. The Task Manager reads it again. After an hour it is `unknown`. When the model cannot be called for want of a key, the page asks for the key and the hour does not run. Adding the key reads the failure, and starts nothing. |
| A condition cannot be read | It is `unreadable`, never `over`. Steps that depend on it are left out, and the page names what did not answer. The others stay. |
| The state changed between the page and the press | `check` refuses with the current steps. The page shows them in place, with one line on what changed. Nothing is spent. |
| Two people press at once, or Muxxy and a person do | The row's lock orders them. The second is refused, since the task is queued. |
| A step's own call fails, such as a reopen GitHub refuses | The stop is not answered. The step is offered again with the error beside it. |
| A split is under way | No step is offered, Cancel included, and no start is accepted. Undo split is the one exception (see A split). |
| The Task Manager has not looked since the task stopped | The page shows the stop and no steps until it has, as `moves.behind` does today. |
| A cause the running code does not know, during a deploy | It is `unknown`. |
| An event is lost or late | The timer's turn finds the change. A lost event for an announced column is also logged as Muxxy's defect, and `change_found` tells the pages. |
| A key is saved before the press on Add a model key is noted | The press's own event wakes the Task Manager. It finds the condition over and starts the task. |
| A person edits the issue while a run is going | The run keeps its text. The stop holds that text's hash, so the edit counts as a change after it. |

## Where it shows

Each surface draws `of`, and decides nothing:

- the task's page: its header, the Task Manager panel, `TaskPage.tsx`'s own hints and `BudgetHold.tsx`;
- Needs you, on the Overview and the goal's page, `goal_standing.py`, and the grouped failures of `GoalFailures.tsx`;
- the Board's cards, and the Set aside box, whose Run again becomes the issue's own first step;
- Unstick. It presses the first step of each stuck task when that step needs no reading: `run_again`, `stronger`,
  `fix_stronger`, `rerun_check`, `review_again`, `resolve_and_merge` and `merge`. It lists the rest with who has them;
- the Health page's send to the self-healing goal (`health_api._retry_ended`);
- the tracker's comment and the goal's update (`updates.py`), which name the first step;
- the commands that voice and the command list use;
- the Task Manager, for its own steps.

A group's "all" button is drawn only when the first step is the same for every task in it.

Some actions on other records can start a stopped task. An accept of Fix with AI is an edit. An approver's review again
(`approval_api.py`) goes through `check`. Undo split and Improve again on a document start new work that a person asked
for, and take no `Checked`. A goal's resume and reopen start only what the rules above let start.

`said.py` keeps one sentence for each stop and one label for each step, as `docs/specs/needs-one-place.md` asks. Its
sentences that end in "then retry the task" are rewritten to say what happens after the step, such as "The task starts
by itself once you add the key."

## Build plan

Each part is one pull request, merged in order. Part 5 is two.

1. **Record.** `tasks.stop`, its writers and answers, `stops.standing`, the five other additions, `task_stop_changed`
   and the announced columns. No page changes.
2. **Decide.** The package and `of`. Add `mh stop-steps`, which reads production's stopped tasks and prints, for each,
   what today's rules offer, what `of` offers, and how its next run ended. It writes nothing. For each cause it counts
   the past retries the new rules would have refused, what those that failed the same way cost, and how many went on to
   pass. It reads closed tasks too, since a retry that passed ends in one. An old record may lack what a decision needs,
   such as the issue's words at that time. Those are counted apart, never as agreeing. From this part on, the Task API
   also works out `of` before each retry changes the task, a person's or Muxxy's. It notes on the stop whether `of`
   offered that step (nullable `was_offered`), and the command says how the run after it ended. Part 6 waits until both
   have been read: a row that would have refused retries that passed is corrected first. It also counts stops where a
   provider refused the payer's own key or credit, which read as an outage today and would need their own reading.
3. **Events find the stopped task.** The standing's `condition` and `about`, `Woken.people`, the wakes in the table of
   events, the one rule in `reached`, the conditions in `waits.py`, and `task_standing` when the steps change. The Task
   Manager still acts by today's rules. `task_stopped` keeps version 1 until part 6 adds a sysadmin's needs. From this
   part on, a task that waits for a merge goes on at the merge.
4. **Every start is checked under the lock.** `Checked` in the store. It refuses a start when the task or its stop
   changed since they were read, or while its issue is being split. It does not yet refuse a step the table leaves out.
   `refresh` and its callers.
5. **A split is one piece of work.** Two pull requests, so that no planner sends what an older Task API does not know.
   The first adds what nothing uses yet: `start`, `finish` and `end` by the planner's id, `splits_ended`, the store's
   refusals for a marked task, the one renewal after an undo, and the adapters' search among closed issues. The second
   adds `planner.split`, the pass, Undo, `splits.missing`, the need, the card and what a new lead does once. Part 5
   needs parts 1 and 4 only.
6. **Muxxy acts from it.** The optional `step` on the retry route, `NotOffered`, and `pressed`; the Task Manager's and
   `auto_split`'s own steps; the start once a condition is over, or after an edit; version 2 of `task_stopped`;
   `end_merged`; a person's cancel; a sysadmin's need for each stop whose first step is theirs. Those are the stops
   version 2 leaves out of the Inbox. Steps on a `ready` task pass as they do today until part 8. This comes before the
   pages, because their sentences promise it. A page from before part 7 sends no step, and is answered by the rule for a
   caller that sends none (see Steps).
7. **Every page reads it.** The surfaces above, the new labels, and the deletions they allow.
8. **Holds and merges.** A held task's step (`holds.LIFTED_BY`), a held issue's (`actions.LIFTS`) and a ready pull
   request's moves (the rest of `moves.ranked`) move in with their rows as they are, and `moves.py` goes.
9. **Docs.** The design's component table and its principles 5, 6 and 8, and this rule in AGENTS.md: "What a person or
   Muxxy may do next with a stopped task comes from `stop_steps.of`, and nothing starts one without `stop_steps.check`.
   A new cause is a row in `stop_steps/table.py`."

A part that adds a wake or an event also adds its row to `signals.ROWS` and writes the design's table of changes again.

## Tests

No test calls a model, a tracker or GitHub.

- **Every reading in every state.** Each cause, permission, outside system and diagnosis, with and without a pull
  request: the first stop; the same stop after each step in turn; canceled early, late and before it ran; the condition
  over and unreadable; no room in the goal, below and at its ceiling; the goal paused, met and canceled; a system down;
  the issue split. The steps are checked against one recorded file, so a changed row shows as a change to that file.
- **Nothing merges unreviewed.** For each row on a pull request, its checks pass or its conflict clears with no review
  at that commit, and Muxxy sends it to review. One whose code review passed and whose security review did not offers no
  Merge.
- **No wrong step,** over all of those. Each offered step is one its condition lists, or its condition is over or
  nothing is in the way, or it is `open_pull_request` or `cancel`, or a rule under Before any step names it. None is
  offered after it was tried. None starts a run with no room or a needed system down. None is one its route would
  refuse, such as a merge of a failed task.
- **Every start Muxxy makes is bounded,** over all of those: repeated until it stops, by its caps, its 5 starts by a
  condition or its 3 by an edit. A `needs_work` task on a branch that moves during every run ends at its person's steps,
  not with a sysadmin.
- **No dead end,** over all of those: a step this person may press, a named owner, or a named wait.
- **No old stop comes back.** These never show the old stop's steps: a review stop, start over, cancel; a money stop, a
  pushed fix, cancel; a turn stop, a run that opens a pull request, cancel, run again, cancel.
- **Every surface agrees** on the first step: the page, the needs list, the card, Unstick and the tracker's comment.
- **An event reaches the task.** For each condition and each event in its entry: a task that waits on it, and one like
  it that waits on another person, issue, repo or goal. The event alone, with the timer an hour away, moves the first
  and leaves the second as it was. A condition whose event cannot name what it waits on fails. So does a rule under
  Before any step that names neither an event nor the timer.
- **The watch.** A press with its event reports nothing, and neither does a second stop of the same task. A press with
  no event is found once, and `change_found` names the task.
- **Pages hear of new steps.** Each change that alters the steps records one `task_standing`. One that alters nothing
  records none.
- **The change it needs first.** A branch that moved starts nothing before the planner has looked at the stop. An
  unrelated merge starts nothing while an issue makes the change. That issue's close starts the task once. With no
  issue, a merge in its repo starts it, also when the branch was read a moment before. A merge in another repo does not.
  Two tasks that wait on each other each say so and offer Open the goal.
- **Told once.** A stop a sysadmin has, a wrong setting included, gives each sysadmin a need and no Inbox item. One the
  owner has gives an item.
- **An issue another goal took.** The old goal's task offers nothing and links to the new goal, also when the old goal
  is met or canceled, and when the new goal is another person's.
- **The press.** A step made wrong after it was offered is refused with the new steps, and nothing is queued. A retry
  with no `step` never starts over or merges, and changes the model only when it says `complexity: high`. One with a
  `max_usd` never gets more than that. Two presses start one run. No outside call is made under the lock.
- **The edit.** The run's prompt holds the new words. Jira's conversion, a ticked checkbox and Muxxy's own edit start
  nothing. An edit followed by Run on a stronger model runs the new words. So does one made with the sweep stopped,
  before the press or while the task is queued. One that adds an open dependency leaves the task `blocked`, and the
  close of that issue frees it. One that changes only a path's slash is written. An edit keeps the plan's dependencies,
  the ones a person waived, and the finished parts of an undone split. A document's fix keeps its own instructions.
  Taking out the last open dependency frees the task. An issue in In Progress from its own task starts, and one a person
  moved to another status is held. The fourth edit waits for a press. An edited run canceled early offers the new text
  again.
- **The cancel.** A canceled healthy run goes on from its work, also when an outage stopped the run before it. A press,
  then a cancel, then the key arriving starts nothing. A goal reopened after 3 days starts its tasks from the base. A
  label goal's sweep leaves a task a person canceled. A reopened goal starts its tasks again. A step pressed in a met
  goal reopens it, and the goal is not met again before the task starts. An issue that waits on a canceled one names it.
- **The split.** `finish` closes a canceled task, and the original never runs beside its parts. A planner that stops
  after each step in turn, or loses the answer to it, ends with 5 parts and no copy, also when a person closed one in
  between. A part whose answer was lost is found among closed issues, and one not found is asked for again after 10
  minutes and not before. A marked task refuses a Retry, a cancel, and a submit with each `renews` and with none. A
  start that arrives after the split ended marks nothing. A split decided before a person's cancel files nothing. One
  part too large files none. A first part refused uses up Muxxy's one try. With a part missing, its goal is not met when
  the others close, and its owner is asked after 15 minutes. A split that begins as its goal is found done keeps the
  goal open. In a paused goal it is filed, and nothing starts. In a canceled goal it waits, and a reopen goes on with
  it, its parts still open. An original closed by hand ends it. A part starts nothing before its move to the pick-up
  status. A split tells the tracker nothing until its parts are done. A second split of an issue that ran as one hides
  the original again.
- **Undo split.** A part that starts just before the press has stopped before the original starts. A Retry of a part
  during an undo is refused. An undo cut short after each step in turn goes on, and takes no part for done that Muxxy
  closed itself. It works with nothing to take back, its comment included, and on a task the split closed. The original
  is made over once: a submit sent again after it failed or was canceled starts nothing. A second undo keeps the parts
  the first one had done. A part that was split itself is not taken for done. A part a person removed does not hold its
  goal open.
- **Splits from before.** One with no row reads as before, one the intake began is finished, and an empty claim is let
  go as the planner takes the lead. A page from before reads the answers of both routes.
- **VL-16755** as a recorded case gives the steps above.
- **Guards.** `tests/stop_steps/test_one_home.py` fails code outside the package that picks a step from a cause, a store
  call with no `Checked` outside those named, a cause, permission or diagnosis with no row, and a console file that
  chooses a stopped task's buttons.

These change with it: `tests/test_principles.py`; in `tests/supervisor/`, `test_one_wording`, `test_causes`,
`test_cause_lifts`, `test_every_ending`, `test_served_moves`, `test_too_large`, `test_goes_on`, `test_moves` and
`test_failed_by_cause`; in `tests/planner/`, `test_auto_split_failed`, `test_aside_api` and `test_failed_needs`; and
`tests/tasks/test_retry_keeps_work.py`. So do the other tests that call the deleted functions, `tests/conftest.py` and
the console's `Remedies.test.tsx` and `needActions.test.tsx`.

## Out of scope

- **How the planner sizes an issue before its first run.** A better size would prevent some of these stops, and changes
  none of the rules here.
- **Going on from a run that ran out of turns.** Once most of its checks are done, a new run from its work may finish
  sooner than a split. Muxxy starts afresh today. Nothing shows yet how often going on would work. `mh stop-steps`
  counts the stops it would apply to.
- **The steps of a goal or a plan** (approve, plan again, finish), which `planner/actions.py` decides from the plan.
