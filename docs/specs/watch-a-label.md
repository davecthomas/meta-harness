# A goal that watches a label and fixes each issue that gets it

## Why

A team labels issues it wants fixed, such as "security", and wants each one fixed as it comes, with no one
starting a goal for it.

## Where things are

- A goal made from a label takes in every open issue with that label in its repos, through
  `Tracker.list_open(repo, label)`, which every tracker adapter has.
- Every goal is planned before its work starts, and the database holds it to that: a goal is active only with an
  approved plan (migration 0089, `goal_active_has_plan`). `plans.py` refuses a plan with no task and no kept
  issue ("The plan has no tasks").
- An issue that gets the label after the plan was approved waits. The sweep holds it as "joined after its plan was
  approved" (`sweep.py`). At YOLO the planner plans the goal again by itself (`service.sweep_one`); at every other
  level the owner presses Plan again.
- The sweep moves a goal to met once every issue it holds is closed and no task has work left
  (`sweep._complete_if_met`). It runs every minute (`MH_PLANNER_SWEEP_SECONDS`).
- A goal whose `budget_mode` is `block` stops its work at `max_usd`, and the needs list asks to raise it.
- An issue belongs to one goal at a time: `store.link` finds its one link by the issue alone.

So a label goal with no issue cannot start, one whose issues all close ends, and each issue that joins later costs
a whole replan that a person must start below YOLO.

## The flow

On New goal, a person who picks a label turns on **Keep watching this label** and chooses when the goal takes
issues in:

- **As they come**: at every sweep.
- **Once a day**: at a time they pick, in the time zone their browser reports, which the goal keeps.

The goal's autonomy decides who approves each intake's plan and whether fixes merge, as it does for any goal.
The goal page says what the goal watches, when it next takes issues in and what it took in last, with a
**Stop watching** button.

## What changes

1. **The watch setting.** A new nullable column, `planner.goal.watch`: null, `{"mode": "always"}`, or
   `{"mode": "daily", "at": "02:00", "tz": "America/New_York"}`. Only a goal with a label can watch. New goal sets
   it, and `POST /v1/goals/{id}/watch` changes or stops it. A new event type, `goal_watch_set`, records each
   change with who made it.
2. **An empty first plan.** A watching goal's plan may hold no task and no issue. Approving it makes the goal
   active with nothing to run. Every other goal keeps today's refusal.
3. **Never met while watching.** `_complete_if_met` skips a watching goal. Once watching stops, the goal takes
   nothing new, and the sweep moves it to met when its work ends, as it does any goal.
4. **Each intake is a plan revision.** One revising run plans every issue that joined since the last intake.
   Muxxy starts it itself for a watching goal at every autonomy level. A new prompt,
   `plan-goal-intake`, gives the run the new issues in full and the open tasks by title, for dependencies.
   Finished work stays in the plan as it was and stays out of the prompt, so the run's input does not grow with
   the goal's age. Muxxy approves the revised plan at YOLO. At every other level it waits for the owner on the
   Plan page and in the needs list. Issues that join while a revision runs or waits go into the next one, so one
   revision is open at a time.
5. **Daily intake.** A daily goal's sweep follows its tasks and pull requests at every pass. Issues that join
   wait, with the reason "waits for the daily intake at 02:00 America/New_York", and the first sweep after that
   time starts the revision. A daily goal starts one revision a day at most.
6. **Reopened issues.** When an issue the goal fixed reopens with the label, its link goes back to open and it
   joins the next intake. Its earlier task and pull request stay in its history, and the revising run reads them.
7. **Budget.** A watching goal's `budget_mode` is `block`, with `max_usd` $100 unless the person sets another.
   At the budget, no intake starts, joined issues wait, and the needs list asks to raise the budget or stop
   watching, as a budget stop does now. The budget counts from the goal's start.
8. **Console.** New goal shows Keep watching this label when the source is a label. The goal page shows the
   watch line and Stop watching. Help says what a watching goal does.

## Out of scope

- A schedule other than once a day.
- A query beyond one label, such as a label and a priority.
- A budget that resets each month.

## Checks

- A watching goal's empty plan can be approved, and the goal becomes active with no task. A goal that does not
  watch still gets "The plan has no tasks".
- A watching goal with no issue, or with every issue closed, stays active through a sweep. After Stop watching it
  is met once its work ends.
- At Standard, an issue that joins a watching goal starts a revising run with no press, and the revised plan waits
  for the owner. At YOLO, Muxxy approves it.
- Two issues that join while a revision is open go into one later revision.
- The intake prompt holds the new issues in full and no finished task.
- A daily goal starts its revision at the first sweep after its time, in its time zone, and not before. Its
  sweeps still follow its pull requests.
- A reopened issue the goal fixed joins the next intake.
- At its budget, a watching goal starts no revision, and the needs list offers to raise the budget or stop
  watching.
- `goal_watch_set` is in `tests/events/registered_schemas.json`.
- Console: New goal offers Keep watching this label with its two choices. The goal page shows what it watches
  and when it next takes issues in, and Stop watching turns it off.

Paths: src/meta_harness/planner, src/meta_harness/events/types.py, tests/events/registered_schemas.json,
config/prompts, tests/planner, console/src/features/goals, console/src/features/help, docs/technical-design.md
