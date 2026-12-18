# One place decides what needs a person, one place words it, one way in and out of a goal

## Why

On Dec 17 a person removed an issue from a watching goal. Its task had already failed. Three things went wrong:

- **The goal's banner** still said "This goal needs you. Nothing in it is moving: 1 task waits on you". On the same
  page, the Board's Needs attention column said 0.
- **The issue could not be added back.** The label sweep skips a removed issue, and Change goal's picker refuses an
  issue that carries the goal's label, on the grounds that the label brings it in. The removal's own confirmation
  says "To bring it back, use Add issues".
- **The words disagreed.** That one failed task was described five ways, each from a different source:
  - the task page: "edit the issue to do without it, or ask a sysadmin…";
  - the run card: "A system the task's run needs stopped answering";
  - the Jira comment: "Open GitHub at Muxxy's GitHub App…";
  - the banner: "Install Muxxy's GitHub App on the repository, or give it the access it lacks";
  - the Board card: "Needs you: Install the GitHub App".

  The GitHub App was installed and working on that repo the whole time.

These are not three bugs. They are one design fault, repeated:

1. **Membership is recorded twice.** The issue's link (`planner.issue_link`, with `dropped`) says what a goal holds
   now. The task's `goal_id` says which goal created it. Every way out of a goal changes the link. Most leave the task
   as it was. Readers pick one record or the other.
2. **"A person must act" is decided in about twenty places.** AGENTS.md says `planner/needs.py` decides it. In fact
   `supervisor/goals.py`, the Tasks page filter, the task page panel, Unstick, the Activity tab, the Board column, the
   held-issue buttons and the updates panel each decide it again, from the Task Manager's raw `owner` field or from a
   task's status.
3. **One fact has four or five sentences.** `said.py` `KINDS`, `STOPS` and `CAUSES`, `supervisor/explain.py` `RULES`,
   the `ask=` literals in `supervisor/rules.py`, `supervisor/moves.py` `MOVES`, `planner/actions.py` `ASKS`, `_HELD`
   and `said()`, `planner/board.py` `line()`, and text the console writes itself each word the same facts their own way.

Each surgical fix so far moved one reader to the right record and left the rest. PR #1772 did it for a waiting plan.
This spec removes the duplicates instead.

## The rules

1. **One membership.** Only `planner/membership.py` takes an issue out of a goal or filters a goal's tasks for
   current work. Every way out goes through it, and a removed issue comes back through the add route. The removed
   link is the record that an issue left. A task that
   has not ended is canceled as the issue leaves. A task that has ended keeps its status, for spend and history, and
   no reader of current work sees it.
2. **One decider.** Only `planner/needs.py` (with `planner/actions.py`) decides that a person must act, for a goal, an
   issue, a plan or a task of no goal. Every surface that shows, counts or acts on "needs you" reads its answer. The
   Task Manager's `owner` is one of its inputs. No other code reads `owner == "operator"` to decide anything.
3. **One wording.** Only `said.py` holds the sentences for a person about what happened and what to do, one entry per
   fact, keyed by one key. A need carries its sentence. Every surface shows that sentence, and every post to a
   tracker posts it. The console composes none.
4. **One rule per question.** Each of these has one function, and the copies are deleted:
   - whether a task has ended;
   - whether it is moving;
   - what lifts a failure;
   - whether a permission is missing.
5. **Delete what this leaves unused** in the same pull request that stops using it, keeping only what code from the
   pull request before still reads during a deploy.

## What exists, and is reused

| Piece | Today | Becomes |
|---|---|---|
| The goal's issues | `store.links` (not dropped) | The record of what a goal holds; `membership.current` filters a goal's tasks by it |
| Removing an issue | `service.drop`: marks the link, cancels only a live task | `membership.leave` |
| The list of needs | `needs.of_goal`, `actions.for_goal`, `actions.actionable` | Unchanged in role: the one decider, and the only reader of `owner` |
| Who a task waits on | `actions.waits_on_operator`, with the stale (`moves.behind`) and goal-not-active checks | The only such check; `goal_standing`'s copy goes |
| What lifts a failure | `failures.CAUSES` `lift`, `failures.lift_of` | The only source of a failed task's first move |
| A sentence for a person | `said.py` `Kind` | The only source; the other tables merge into it |
| Text to a tracker | `outbound.prepare` | Unchanged; `tracker_progress` posts the need's sentence through it |

## Membership: one way in, one way out

`planner/membership.py` is the one way out of a goal and the one filter of a goal's current work:

- `current(tasks)` and `gone(tasks)`: `gone` finds, in one read of the links, the tasks whose issue left the goal
  they were made for (removed, or held by another goal now), and `current` leaves them out. Every reader of current
  work takes its tasks through `current`: needs, the goal's standing, the Overview's counts, the goal being met,
  Unstick, the talk tools, self healing and repo health. The Task Manager reads `gone` and treats such a task's goal
  as ended (`rules.GOALS` "left"). Readers of history and spend keep reading every task by `goal_id`: goal spend and
  costs, planning spend, the budget, narratives, follow-ons, running time and cancel effects. Money spent stays spent.
- The way back in is the add route (`POST /v1/goals/{id}/issues`, `store.add_refs`), which clears a removal. The
  goal's Work tab lists the issues taken out of it under Removed (`GET /v1/goals/{id}/removed`, `membership.removed`),
  each with Add back, for every kind of goal: a watching goal's Change goal page has no Pick issues, and its label
  skips a removed issue. The removal's confirmation and Help say so. The other ways in (the label sweep, a plan's new
  issues, a split's parts) already go through `store.add_refs` or the sweep's own save; moving them under
  `membership` is a follow-up.
- `end_task`, `left` and `leave`: every way out. `end_task` holds the one rule for the task, `left` is the one
  sender of `issue_dropped`, and `store.mark_removed` the one write. `leave` is the removal itself. The ways out:
  - a person removing the issue, and Change goal's save (`leave`, `end_running`);
  - the goal's repos changing;
  - undoing a split, for each part taken back;
  - the tracker closing it (its live task without a pull request is ended);
  - a task the sweep made for an issue the goal stopped covering meanwhile.

  A plan leaving an issue out touches only an issue with no task, and sends no `issue_dropped`; it is unchanged.

  `leave` marks the link removed and handles the task by one rule:
  - A task that has not ended (`shown.NOT_OVER`, review unresolved included) is canceled, as today.
  - A task that has ended keeps its status. The task machine lets `failed` become only `queued` or `closed`, and
    `closed` would say the work was done. The failure stays a failure for spend and history, which read `goal_id`.
    Nothing asks about it, because every reader of current work takes `membership.current`, which skips it.
  - A task with an open pull request is refused unless `force` is set, as today. With `force`, the task is canceled
    and its pull request stays open. That is the person's choice, so it makes no need.

  `leave` emits `issue_dropped` once (the existing event and schema) and calls `planning.follow`.

Today's five cancel copies go: `service.drop`, `undo_split`, `goal_save`, and the sweep's bind race and closed-issue
cancel. The three places that emit `issue_dropped` become one. Each reads `shown.NOT_OVER` for a task that has not
ended.

Tasks whose issue left a goal before this lands need nothing: `membership.gone` finds them by their links.

## Needs: one decider

`planner/needs.py` stays the decider. The change is that every other decider goes, and its surface reads needs:

| Surface | Decided with | Reads instead |
|---|---|---|
| Goal banner (`GoalStanding.tsx`) | tasks by `goal_id` + `owner` (`supervisor/goals.py` `goal_standing`); refused issues without the set-aside check | `planner/goal_standing.py`: the goal waits on you exactly when nothing moves (`actions.moving`, the one rule) and its needs ask for something. The banner shows that one sentence; the list below says what each thing is. |
| Tasks page "Waits on you" | `has_it=operator` | The tasks the needs list names (the Task API's `ids`), the same set whose status reads Needs you |
| The needs list's rows (`needsYou.ts`) | every task whose record names the operator | The tasks the needs name |
| A set-aside task's page | `PANEL_SET_ASIDE_ASKED`, "It needs you to bring it back" | One opening: the goal goes on without it, and its button brings it back. A set-aside task is no need (first principle 5). |
| Unstick, which takes actions | tasks by `goal_id` + `owner` | The tasks the goal's needs ask about |
| Activity tab (`activity.pr_state`) | status + `owner` | `actions.waits_on_operator`, the needs' check of a task |
| Board's Needs attention | `of_goal` on any goal not ended | `needs.asks_of`, the one rule for whether a goal asks: a paused goal asks only for its Resume, so the header and the Board agree |
| Held-issue buttons (`actions.held_view`) | the hold alone, with a special case for a watching goal's plan wait | `lifts_itself` for every hold, the check the needs use |
| The goal's update (`updates.py`) | model output | A need about an issue the goal removed is dropped; the rest go through `actionable` as before |

The Task Manager keeps deciding the next step and whose it is (`supervisor/rules.py`). It reads `membership.gone`, so
it never takes a move on a task whose issue left. `actions.moving` is the one rule for whether a task moves: the Task
Manager's current record asking a person outranks the failure's cause, and a running task that waits on a budget moves
only as its record says.

**A GitHub App is asked for only when an error proves it is missing.** `GrantMissing` and `RepoNotInstalled` come only
from the App's own call (`code_hosts/github.py` `app_failed`), and the run records them as its cause. GitHub's refusal
words ("Resource not accessible by integration") prove nothing: a goal that acts as a person reaches GitHub through
their connection, where no App is involved.

## Said: one cause, one sentence

### Why merging tables is not enough

A stopped task's cause is read twice today, by two classifiers that can disagree:

- `supervisor/failures.py` `of` reads the record's cause (`CAUSES`), else its words (`from_words`). The Task Manager
  decides from it (`rules.py`), so the task page (`KINDS[decision kind]`), the needs sentence (the rules' `ask=`) and
  the Board's label (`actions.ASKS`, `LIFT_ASKS`) follow it.
- `supervisor/explain.py` `diagnose` reads the reason again with rules of its own (`explain.RULES`). `said.stop`
  words its answer (`STOPS`), and the tracker comment (`tracker_progress.py`), the status event the run card shows
  (`path.ts`), the issue card and FailureGroups follow it.

On VL-16486 the Task Manager asked for the GitHub App while the run card said "A system the task's run needs stopped
answering" and the Jira comment a third thing. One sentence per fact needs one classifier first.

### Design

1. **One classifier.** `failures.of` is the only reading of a failure's cause. `explain.diagnose` takes its kind from
   `failures.of(task)`: a rule in `explain.RULES` that `failures` lacks moves into `failures.CAUSES` (or its words),
   and `explain.RULES` goes.
2. **One sentence per cause.** A cause's entry in `said.py` holds what happened and the step that lets the task go
   on. `STOPS`, the `run_*` and permission entries of `KINDS`, `CAUSES` (set-aside), and the cause and fix texts in
   `explain.py` merge into it, keyed by the cause `failures` names. The Task Manager's decision for a stopped task
   records that cause, and its sentence is the entry's.
3. **One ask per lift.** What lifts a cause (`failures.CAUSES` `lift`) has one entry: its sentence and its button's
   label. `moves.MOVES` text, `actions.ASKS` and `LIFT_ASKS` for lifts, and the asks in `rules.PERMISSIONS` read it.
   The sandbox's first move is `failures.PERMISSION_LIFTS["sandbox"]`, and the other two copies go.
4. **The GitHub App is two causes.** The App not installed on the repo (`RepoNotInstalled`, "is not installed")
   asks to install it. The App lacking a permission (`GrantMissing`, "Resource not accessible by integration") names
   the permission and asks a sysadmin to grant it in the App's settings. Neither tells a person to install an App
   that already reaches the repo.
5. **Every surface shows the one sentence:** the task page, the needs sentence, the Board's label, the tracker
   comment, the status event and the run card. The run card's timeline keeps the words a status change recorded,
   as history.
6. **The rest of the duplicates, by the same rule:**
   - `HELD` and `actions._HELD` are one table. The tracker reply (`tracker_replies.py`) posts its entry, not the
     raw hold reason.
   - `PANEL_OPENS`, `STEP_OF_OWNER` and `goal_standing.HELD` are one set of owner and step words.
   - The console composes none of these: `path.ts`'s "Muxxy ran it again", `waitWords.ts` `blockedWait` and the label
     copied in `TaskManagerPanel.tsx` go.
7. **A guard test** fails a module other than `said.py` that defines a sentence for a cause or a lift (an `ask=`
   literal, a "then retry the task." string), and a console file that composes one.

## Dead code removed

Found unused today:
- `supervisor/goals.py` `MOVING_OWNERS`
- `said.py` `Said.as_dict`
- `said.py` `DECISION_KINDS` and `needs.py` `forget_watch`, used only by tests: they move into the tests or go.
- The empty `NOT_MOVED` lists in `tests/test_ai.py`, `tests/test_errors.py` and `tests/test_prompts.py`: the check
  stays, with no list.
- The four copies of the "mark the link closed" wrapper (`undo_split.py`, `close_removed.py`, `cancel_issues.py`,
  `sizing_api.py`): one function in `store.py`.
- `goal_edits.py`'s SQL over `tasks.task`: it reads `issues_view`, which already says it never reads the task
  service's tables.

Left unused by this change, deleted as each part lands:
- every code path listed above as a copy;
- `actions.waits_on_operator`'s duplicates;
- `goal_standing`'s counting;
- `tasks/store.py`'s `has_it=operator` filter, once the Tasks page reads needs;
- `explain.RULES`, `STOPS` and `CAUSES` as separate tables.

## Build plan

Each part is its own pull request, merged in order. Each refactors first, so behavior changes only where the part
says.

1. **Membership.** Add `planner/membership.py`, and move every way out onto it. The five cancel copies and the
   three `issue_dropped` emits go. The Work tab lists removed issues with Add back, and the removal text is fixed.
2. **Current work reads membership.** Every current-work reader takes `membership.current`, and the Task Manager
   treats a task whose issue left as of an ended goal. A guard test (`tests/planner/test_membership_readers.py`) fails
   code that reads a goal's tasks by `goal_id`, except a named list of history, spend and lifecycle readers.
3. **One decider**, in two pull requests: the goal's standing from its needs and one moving rule, then every other
   surface in the Needs table.
4. **One cause, one sentence**, in three pull requests:
   - 4a, one classifier: `explain.diagnose` reads `failures.of`; `explain.RULES` goes. The GitHub App's two causes.
   - 4b, one sentence per cause and one ask per lift: the tables merge into `said.py`, the decision records its
     cause, and every surface reads the entry.
   - 4c, the remaining duplicates (holds, owner words, the console's own sentences) and the guard test.
5. **Docs.** `docs/technical-design.md` and AGENTS.md describe membership, the one decider and the one wording, and
   name the guard tests.

## Tests

No test calls a model, a tracker or GitHub.

- For each way out of a goal (person, Change goal, repos change, plan leave-out, undo split, tracker close, another
  goal, split): the banner, the needs list, the Board, the Overview, the Tasks page, the task page and the Task Manager
  all say nothing waits on the issue. Its failed task stays failed, and goal spend still counts it.
- A removed issue is listed under Removed on the Work tab, and Add back holds it again, for a watching goal too.
- The banner and Board's Needs attention count the same items in every case the inventory found: a removed issue's
  failed task, a refused issue set aside at Assertive or YOLO, a retry pressed since the Task Manager's last pass, a
  forced removal with an open pull request, a paused goal with an issue held for size, and an issue held for gaps at
  Assertive or YOLO.
- The same failed task shows the same sentence on the Board card, the task page, the needs list, the tracker comment
  and the run card, for every cause `failures` names (part 4).
- The GitHub App not installed and the App lacking a permission each get their own sentence and button; neither
  asks to install an App that reaches the repo (part 4).
- The guard tests from parts 2, 3 and 4.

## Open questions

- When a watching goal's label is taken off an issue, does the issue leave the goal? Today nothing happens: the watch
  reads only labeled issues. This spec leaves it as it is.
- Should a task canceled because its issue left keep its branch for a later add-back to start from? Today an issue
  added back starts with no task (`store.py` clears `task_id`). This spec keeps that.
