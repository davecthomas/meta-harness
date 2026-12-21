# A run that is still going at its checkpoint hands its work to a stronger model

## Why

Muxxy sized task t-4ae681d38ef5 (VL-16755) medium, so the size cap held it at the standard tier. Its route event shows the
standard tier's first model in production is Sonnet on `pi-lean`, which allows 80 turns. The run used all 81 and
failed. The Task Manager then ran the task again on the complex tier, and that run started over from the base. Its
first 81 turns, about 43 minutes and $2.75, were thrown away.

Nothing watches a run between its start and its limit. The sizer, the tier cap and auto-split each act once before
the run or once after it fails. So a run on a model too weak for its work spends its whole budget first.

## What the data says

Production events from 2026-11-15 to 2026-12-21, coding runs only:

| Runs | Count | Median turns | 90% done by | 95% done by | 99% done by |
| --- | --- | --- | --- | --- | --- |
| Standard tier, finished | 423 | 12 | 30 | 40 | 54 |
| Standard tier, stopped at the 80-turn limit | 7 | 81 | | | |
| Complex tier, finished | 89 | 39 | 81 | 118 | 156 |
| Easy tier, finished | 18 | 6 | 7 | 13 | 13 |

- **The default is 50 turns.** A checkpoint hands over every run still going at it, including runs that would have
  finished. At 40, that is 21 finished standard runs against the 7 that failed. At 50 it is 5 against the same 7,
  and each failed run loses 10 more turns before Muxxy hands it over. A Sonnet turn and an Opus turn cost about the
  same here ($2.75 for 81 turns against $5.08 for 152), so 50 costs less.
- **The trigger is turns alone.** Most long runs kept no checklist, and runs that went on to finish showed 0 of 5 and
  0 of 7 steps done at turn 40.
- **The size cap stays.** 38 tasks had their tier capped at standard by their size. Of the 25 whose first run's end
  is known, 23 finished and 2 hit the limit.

## What changes

1. **A setting.** Advanced, Tasks and runs: "Turns before a stronger model takes over" (`step_up_turns`). A whole
   number, default 50. 0 turns it off.
2. **Which runs it applies to, decided before the run starts.** A task's coding run whose pair is one of the
   route's own candidates, when the route found a tier above it whose first model is a different model than the
   run's, and the task has not stepped up before in this workflow. Not a pinned task, a planning or smoke task, a
   task making several attempts at once, or a fix or review run. The tier above must be at or under the task's own
   `max_tier`. In a workflow from before this change, which cannot tell its `max_tier` from the size cap, the ceiling
   it has holds. A run whose profile allows no more turns than the setting has no checkpoint.
3. **The route finds the tier above.** The route activity already reads every tier. It also returns the tier above
   the one it picked, that tier's models (filtered by the goal owner's keys) and its thinking level. No second
   classifier call happens, and the step up never has to route.
4. **The harness stops at the checkpoint.** When a turn ends with tool calls applied and the run has used
   `step_up_turns` turns, the harness stops it after that turn. A turn with no tool calls is the agent finishing, and
   the run ends as it would anyway. An operator's stop and a goal's pause win over a step up. A run that called
   `blocked` or `needs_work` is not stepped up. The run ends `ERROR` with the end reason `step_up`. A workflow on old
   code, as after a rollback, reads that as a failed run and publishes nothing.
5. **The workflow hands the work over.** `_try` reads the end reason `step_up` as the decision `step_up`, before the
   generic path. The workflow keeps the run's work as an unpushed commit, records a route to the tier above (method
   `step_up`), and that tier's first model goes on from the kept work. Its prompt starts with a handover brief.
6. **The handover brief.** A prompt file, `config/prompts/step-up-handover.txt`, filled by an activity: the turns the
   last model used, its checklist with each step's status, and its notes (the run's summary, or the one Muxxy writes
   from its record). It tells the new model to read the work in the workspace first, keep what is right and finish
   the task. The checklist comes from the run's record, which `HarnessResult` now holds.
7. **Records and views.** `attempt_finished` gets version 3, which adds the decision `step_up`. Muxxy records only
   that decision under version 3. Every place that shows or counts a run's end treats `step_up` as a handover. These
   are the attempt's words ("Handed over"), the Timeline, the task's path, the failure and spend views, the planner's
   failure reasons and the run loop's "did not finish" warning. One console helper, `handover.ts`, answers for each.
8. **Reviews.** The model handed over from counts as one that wrote the change, so it never reviews it.
9. **Spend.** The stronger run counts against the same task spend limit as every other run.

The new path is behind `workflow.patched("run-step-up")`.

## How it reuses what exists

- **One way to stop after a turn.** The harness's operator stop and the step up share one check at the end of a
  turn, which returns the stop to make, if any.
- **One way to keep work.** The handover keeps the run's work with the step a paused run and a retried task already
  use (`pause_activities.keep_paused_work`).
- **One way to go on from kept work.** The run loop had two copies of "the next run goes on from kept work": a paused
  run (`resume_from` and `resumed`, told `RESUMED`) and a retried task (`_go_on`, told `RETRIED`). A step up would be
  a third. They become one value: the run to go on from, the pair that goes first (or none, for the route's first),
  and what the next run is told first.
- **Two ceilings, named apart.** The task's spec holds its own `max_tier` beside the ceiling, so the step up can
  pass the size cap and still stop at a person's `max_tier`.
- **One reader for the setting.** The run activity reads `step_up_turns` with `advanced.value`. The workflow only says
  whether the run may step up, since a workflow cannot read settings.

## What this does not change

- The size cap, the sizer and auto-split.
- Fix and review runs in the review loop.
- A run that hits its turn limit on the top tier. That still fails, and auto-split takes it, since the task's last
  route is then the top tier.

## Follow-ups

- When a run hits its limit and the Task Manager retries it on a stronger model, the retry starts from the base. With
  the step up in place this happens only where no step up was possible.
- When the stronger model's run fails on the provider's side, the next model starts from the base, as after a pause
  or a retry today.

## Checks

- Harness tests: a run stops after the turn that reaches `step_up_turns` and ends `step_up`; a last turn with no
  tool calls finishes; an operator's stop wins; a run that called `blocked` ends `blocked`.
- Workflow tests: a run ending `step_up` hands its work to the tier above's first model from the kept commit, with
  the brief and a recorded route; it passes the size cap, stops at `max_tier`, and happens once; a same-model tier
  above gets no checkpoint.
- A replay history of the new path, and the old histories still replay.
- `uv run pytest -q tests/run_service tests/supervisor tests/config tests/events tests/planner`, `npm test` and
  `npm run typecheck` in `images/harness-pi`, and `npm test` in `console`. CI runs the zero-cost end-to-end check and
  `make image-checks`, which a harness change needs.
