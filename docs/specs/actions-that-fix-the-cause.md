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

`stop_steps.of(tasks)` gives each stopped task the stop that stands, who has the task and its steps in order. The
pages, the routes and the Task Manager still choose steps by rules of their own. The parts below make each of them
use this answer, and add the check at the press:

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

## Two questions still asked in more than one way

- **Is the task too big for one run?** `sizing_api.outgrown`, `auto_split.splittable` and the Split dialog ask
  `too_large.py`, which needs the status `failed`, so a cancel hides the answer. They ask the test `stop_steps` uses,
  of the stop that stands.
- **Has the goal room for the next run?** Admission asks a weaker question than `budget_request.room`, so a task can
  be started only to be held. Both call the one function.

## Steps

`steps.py` names the route a person's press takes. Muxxy's own steps go through `drive`, which keeps the count of what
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

**When a condition is over,** Muxxy starts the task through `check`, as `decide.py` says. At Ask, or after a person's
cancel, it does so only when a press asked for it. Otherwise it offers the start as a step.

**A press asks for a start** when it is noted on the newest stop. So a cancel after a press withdraws it, and Cancel on
a canceled task that waits on a press does the same. A sysadmin's press does not start a task that a person canceled.
A drain for a deploy or a resize of the VM is not the kill switch: a press then queues the task, and it starts once the
drain ends.

**A step pressed in a met goal** reopens the goal in the same action, as `aside_api` does today, and takes the issue
back.

**After a merge.** The six `merge_checks_*` kinds stop once the pull request has merged. The issue's work is done, and
the failure belongs to the default branch. `end_merged` first calls `base_repair.look` for the repo, which runs failed
checks on the branch's newest commit again. Then it closes the task as merged. From an active goal's sweep,
`planner/base_fix.py` starts one fix task or asks once. Without that call nobody would look at a commit whose checks
never finished, until another task did.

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
- **A canceled task that waits for another change** keeps a true `waits_on`. `first_changes.look` reads only failed and
  unresolved tasks today, so a canceled one's wait on an issue no goal has would never end. It also takes a closed issue
  off that list for a canceled task. A cancel clears the reason from the task's row, so it reads the stop that stands.
  It finds and files nothing for such a task.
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

When the tracker does not answer, the press is refused, as for any system a run needs, and a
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
- `task_stopped` gains version 2, which says who has the first step, the owner or a sysadmin. When the task has a row
  in `tasks.stop`, the event's id comes from that row, so the stop is told once. A blocked or ready task has none and
  keeps an id of its own.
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

When another goal has the task's issue now, the page links to that goal, or says "another person's goal" to someone who
may not see it. When the goal has no room for the next run, the page adds one line on what the goal has left. When no
step is left and nobody else has the task, it says "Start a new task with a smaller or clearer request" and offers
Cancel.

For VL-16755, the page says "The task ran out of turns, and a stronger model did not finish it either." It offers
**Split into smaller issues**, then **Edit the issue**. One line says the smaller issues wait until the goal has more
money, and that a sysadmin can raise that limit.

Some actions on other records can start a stopped task. An accept of Fix with AI is an edit. An approver's review again
(`approval_api.py`) goes through `check`. Undo split and Improve again on a document start new work that a person asked
for, and take no `Checked`. A goal's resume and reopen start only what the rules above let start.

`said.py` keeps one sentence for each stop and one label for each step, as AGENTS.md asks. Its sentences
that end in "then retry the task" are rewritten to say what happens after the step, such as "The task starts by itself
once you add the key."

## Build plan

Each part is one pull request, merged in order. Part 5 is two. The numbers start at 4 because the code and the pull
requests name the parts by them.

4. **Every start is checked under the lock.** `Checked` in the store. It refuses a start when the task or its stop
   changed since they were read, or while its issue is being split. It does not yet refuse a step the table leaves out.
   `refresh` and its callers.
5. **A split is one piece of work.** Two pull requests, so that no planner sends what an older Task API does not know.
   The first adds what nothing uses yet: `start`, `finish` and `end` by the planner's id, `splits_ended`, the store's
   refusals for a marked task, the one renewal after an undo, and the adapters' search among closed issues. The second
   adds `planner.split`, the pass, Undo, `splits.missing`, the need, the card and what a new lead does once. Part 5
   needs part 4 only.
6. **Muxxy acts from it.** The optional `step` on the retry route, `NotOffered`, and `pressed`; the Task Manager's and
   `auto_split`'s own steps; the start once a condition is over, or after an edit; version 2 of `task_stopped`;
   `end_merged`; a person's cancel; a sysadmin's need for each stop whose first step is theirs. Those are the stops
   version 2 leaves out of the Inbox. Steps on a `ready` task pass as they do today until part 8. This comes before the
   pages, because their sentences promise it. A page from before part 7 sends no step, and is answered by the rule for a
   caller that sends none (see Steps). Before Muxxy starts anything from this answer, it also closes these gaps:
   - Muxxy's own `start_over` needs what is left of the task's money to cover a coding run, and its own merge that still
     needs a security review costs a review. A task that makes several attempts at once needs room for one at least.
   - The activities that clone, publish and merge turn `GrantMissing` into a plain `CodeHostError`, so their stops do
     not say which permission the App lacked.
   - `mh stop-steps` and `was_offered` are read first. A row that would have refused retries that passed is corrected.
7. **Every page reads it.** The surfaces above, the new labels, and the deletions they allow.
8. **Holds and merges.** A held task's step (`holds.LIFTED_BY`), a held issue's (`actions.LIFTS`) and a ready pull
   request's moves (the rest of `moves.ranked`) move in with their rows as they are, and `moves.py` goes.
9. **Docs.** The design's component table and its principles 5, 6 and 8, and this rule in AGENTS.md: "What a person or
   Muxxy may do next with a stopped task comes from `stop_steps.of`, and nothing starts one without `stop_steps.check`.
   A new cause is a row in `stop_steps/table.py`."

A part that adds a wake or an event also adds its row to `signals.ROWS` and writes the design's table of changes again.

## Tests

No test calls a model, a tracker or GitHub.

- **Every start Muxxy makes is bounded,** over every reading in `tests/stop_steps/every_reading.json`: repeated until it
  stops, by its caps, its 5 starts by a condition or its 3 by an edit. A `needs_work` task on a branch that moves during
  every run ends at its person's steps, not with a sysadmin.
- **Every surface agrees** on the first step: the page, the needs list, the card, Unstick and the tracker's comment.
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
- **Guards.** `tests/stop_steps/test_one_home.py` also fails code outside the package that picks a step from a cause, a
  store call with no `Checked` outside those named, and a console file that chooses a stopped task's buttons.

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
