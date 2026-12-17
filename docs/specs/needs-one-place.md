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

1. **One membership.** Only `planner/membership.py` changes which issues a goal holds or reads them for current work.
   Every way in and every way out goes through it. The removed link is the record that an issue left. A task that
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
| The goal's issues | `store.links` (not dropped) | `Membership.of`, which also joins each link's task |
| Removing an issue | `service.drop`: marks the link, cancels only a live task | `Membership.leave` |
| The list of needs | `needs.of_goal`, `actions.for_goal`, `actions.actionable` | Unchanged in role: the one decider, and the only reader of `owner` |
| Who a task waits on | `actions.waits_on_operator`, with the stale (`moves.behind`) and goal-not-active checks | The only such check; `goal_standing`'s copy goes |
| What lifts a failure | `failures.CAUSES` `lift`, `failures.lift_of` | The only source of a failed task's first move |
| A sentence for a person | `said.py` `Kind` | The only source; the other tables merge into it |
| Text to a tracker | `outbound.prepare` | Unchanged; `tracker_progress` posts the need's sentence through it |

## Membership: one way in, one way out

`planner/membership.py` holds a `Membership` for one goal:

- `of(goal) -> list[Member]`: the issues the goal holds now, each with its link and its task (or none). Every reader
  of current work takes this. That includes needs, the goal's standing, the Board, progress, the Overview's counts,
  the goal being met, standing-still and last-change, splits, Unstick, the Task Manager's moves, the talk tools, self
  healing and repo health. Readers of history and spend keep reading every task by `goal_id`: goal spend and costs,
  planning spend, the budget, narratives, follow-ons, running time and cancel effects. Money spent stays spent.
- `join(goal, ref, by, why)`: every way in. That covers the label sweep, Add issues, a plan's new issues and a split's
  parts. It is also the way back in: joining a removed issue clears its removal. Change goal's picker offers a removed
  issue that carries the goal's label, marked "Removed", and picking it adds it back. The removal's confirmation then
  tells the truth.
- `leave(goal, ref, by, why, force=False)`: every way out. That covers:
  - a person removing the issue;
  - Change goal's save (`leave`, `end_running`);
  - the goal's repos changing;
  - a plan leaving it out;
  - undoing a split, for the original and for each part taken back;
  - the tracker closing it;
  - another goal taking it;
  - a split replacing it.

  `leave` marks the link removed and handles the task by one rule:
  - A task that has not ended (`shown.NOT_OVER`, review unresolved included) is canceled, as today.
  - A task that has ended keeps its status. The task machine lets `failed` become only `queued` or `closed`, and
    `closed` would say the work was done. The failure stays a failure for spend and history, which read `goal_id`.
    Nothing asks about it, because every reader of current work takes `Membership.of`, which skips the removed link.
  - A task with an open pull request is refused unless `force` is set, as today. With `force`, the task is canceled
    and its pull request stays open. That is the person's choice, so it makes no need.

  `leave` emits `issue_dropped` once (the existing event and schema) and calls `planning.follow`.

Today's five cancel copies go: `service.drop`, `undo_split`, `goal_save`, and the sweep's bind race and closed-issue
cancel. The three places that emit `issue_dropped` become one. The ended-status sets in each copy (NOT_OVER,
`not in OVER`, STARTED, UNSTARTED_OR_RUNNING) become one function in `shown.py`.

Tasks whose issue left a goal before this lands need nothing: their links are already removed, so `Membership.of`
skips them from the day part 2 lands.

## Needs: one decider

`planner/needs.py` stays the decider. The change is that every other decider goes, and its surface reads needs:

| Surface | Decides today with | Reads instead |
|---|---|---|
| Goal banner (`supervisor/goals.py` `goal_standing`, `GoalStanding.tsx`) | tasks by `goal_id` + `owner`; refused issues without the set-aside check | The goal's needs. `standing` keeps its shape (state, reason, ask, yours) and is built from them. |
| Tasks page "Waits on you" (`tasks/store.py` `has_it=operator`) | `owner`, no link or stale check | The task ids in `GET /v1/needs` |
| Task page "I need you on this one" (`moves.has_it`, `moves.asks`, `said.panel`) | `owner` | The task's need, when it has one |
| Unstick (`unstick_api.step_for`, `stuck`), which takes actions | tasks by `goal_id` + `owner` | `Membership.of` and the needs' actions |
| Activity tab (`activity.pr_state`) | status + `owner` | The pull request's task need |
| Board's Needs attention column (`board.column`) | `of_goal` on any goal not ended | The same needs, so a paused goal's need is counted in the header too |
| Held-issue buttons (`actions.held_view`) | the hold alone; `lifts_itself` only for after-plan holds | `lifts_itself` for every hold, the same check the needs use |
| Set-aside button (`board.set_aside_retry`) | the link's `set_aside` | The need for it |
| Updates panel (`updates.py`), report facts (`overview.goal_facts`), talk tools | model output, every task | The goal's needs; a model may word them, not add to them |

Needs covers paused goals with something held, so the Board, the header and the banner count the same items.

The Task Manager keeps deciding the next step and whose it is (`supervisor/rules.py`). It works from `Membership.of`,
so it never takes a move on a task whose issue left. `has_it`, `waits_on_operator` copies and `goal_standing`'s
`yours` and moving counts are deleted.

**A permission is asked for only when an error proves it is missing.** `RepoNotInstalled` and `GrantMissing` from
`code_hosts` prove it. A model's reading of a failure may not set `facts.permission` (`supervisor/loop.py`). The one
mapping is `failures.lift_of`. The sandbox's first move today differs between `failures.py` (`edit_issue`) and
`rules.py`/`moves.py` (`open_egress_setting`). It gets one entry, in `failures.CAUSES`.

## Said: one wording

Each fact gets one entry in `said.py`, keyed by one key: a failure cause, a hold kind, a need action or a goal state.
An entry is a `Kind`: what happened (one or two sentences), what to do, and its button's label. A need carries the
`Kind` it was built from, served.

These merge into that one table, and the copies are deleted:

- `STOPS` and `explain.RULES`: one entry per diagnosis.
- `KINDS` `failed_*`, `CAUSES` and the failed-situation asks in `rules.py`.
- `KINDS.next` and each matching `ask=` literal in `rules.py`. The ask is read from `said.py`.
- `HELD` and `actions._HELD`. The tracker reply (`tracker_replies.py`) posts the entry, not the raw hold reason.
- The sandbox entries `needs_sandbox_change` and `sandbox_blocked`, which are the same text twice.
- `moves.MOVES` text, `STEP_OF_OWNER`, `PANEL_OPENS` and `goals.HELD`, as one set of owner and step words.
- `actions.ASKS` and `LIFT_ASKS` become the entries' button labels.

Every surface shows the need's served `Kind`: the banner, the Board card, the task page, the Tasks page, the needs
list, the tracker comment (`tracker_progress.py`) and the run card. The run card's timeline keeps the words a status
change recorded, as history, and its current step shows the current `Kind`. The console writes none of these:
`GoalStanding.tsx`'s fallback, `path.ts`'s "Muxxy ran it again", `waitWords.ts` `blockedWait` and the label copied in
`TaskManagerPanel.tsx` go.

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

1. **Membership.** Add `planner/membership.py` and move every way in and out onto it. The five cancel copies and the
   three `issue_dropped` emits go. The picker offers a removed labeled issue back, and the removal text is fixed.
   Behavior change: a removed labeled issue can be added back.
2. **Current work reads membership.** Every current-work reader in the table above takes `Membership.of`, the Task
   Manager included. A guard test fails code outside `membership.py` that reads a goal's tasks by `goal_id`, except a
   named list of history and spend readers.
3. **One decider.** Every surface in the Needs table reads needs. `goal_standing` builds `standing` from them. The
   permission rule and the one sandbox move land here. A guard test fails code outside `needs.py` and `actions.py`
   that reads a task's `owner` to decide a person must act. It replaces the `display only` pass `GoalStanding.tsx`
   has in `tests/planner/test_needs.py` today.
4. **One wording.** The tables merge into `said.py`, needs carry their `Kind`, and `tracker_progress` and
   `tracker_replies` post it. A guard test fails a console file that writes a sentence a `Kind` holds, and a Python
   module outside `said.py` that writes an ask literal.
5. **Docs.** `docs/technical-design.md` and AGENTS.md describe membership, the one decider and the one wording, and
   name the guard tests.

## Tests

No test calls a model, a tracker or GitHub.

- For each way out of a goal (person, Change goal, repos change, plan leave-out, undo split, tracker close, another
  goal, split): the banner, the needs list, the Board, the Overview, the Tasks page, the task page and the Task Manager
  all say nothing waits on the issue. Its failed task stays failed, and goal spend still counts it.
- A removed issue that carries a watching goal's label is offered in the picker as removed, and adding it back takes
  it in on the next sweep.
- The banner and Board's Needs attention count the same items in every case the inventory found: a removed issue's
  failed task, a refused issue set aside at Assertive or YOLO, a retry pressed since the Task Manager's last pass, a
  forced removal with an open pull request, a paused goal with an issue held for size, and an issue held for gaps at
  Assertive or YOLO.
- The same failed task shows the same sentence on the banner, the Board card, the task page, the needs list and the
  tracker comment.
- A failure a model reads as a missing permission, with no `RepoNotInstalled` or `GrantMissing` behind it, makes no
  install-the-app ask.
- The guard tests from parts 2, 3 and 4.

## Open questions

- When a watching goal's label is taken off an issue, does the issue leave the goal? Today nothing happens: the watch
  reads only labeled issues. This spec leaves it as it is.
- Should a task canceled because its issue left keep its branch for a later add-back to start from? Today an issue
  added back starts with no task (`store.py` clears `task_id`). This spec keeps that.
