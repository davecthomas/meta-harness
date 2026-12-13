# The New goal steps become shared parts

## Why

`console/src/features/goals/NewGoal.tsx` draws the four New goal steps inside one component of 1,086 lines. The
Change goal page (`docs/specs/change-goal-page.md`) shows the same steps, filled in from a goal, with some fields
locked. Two copies of the steps would soon differ, so the steps move into parts that both pages use.

## What we want

- **One folder of steps**, `console/src/features/goals/steps/`:
  - `StepPanel`: the `Panel` in `NewGoal.tsx` today, with its number, question, folded answer and pencil. It gains
    a locked state: a lock in place of the number, no pencil, and "Set when the goal was created. It can't be
    changed." at the right.
  - `SourceStep`, `WhereStep`, `MadeOfStep` and `RunsStep`: steps 1 to 4, as `NewGoal.tsx` draws them now.
  - `useGoalForm(initial?)`: every value the form holds today, and each step's answer line. That covers the
    source, repos, tracker and its settings, label, picked issues, title, description and spec. It also covers
    Create an epic, Plan only, autonomy, budget, allowed overage, priority, parallel tasks, plan review and Start
    after.
- **Fields that can be locked.** Each step takes `locked`, a set of field names. A locked field shows its saved
  value read-only, with a lock icon and "Set when the goal was created. It can't be changed." A step whose every
  field is locked folds to its answer as a locked panel.
- **One copy of that sentence.** "Set when the goal was created. It can't be changed." lives in one constant. The
  steps use it, and so does the goal's Settings tab (`tabs/SettingsTab.tsx`, and `AssigneeField` and
  `ParentField` in `GoalFields.tsx`), which write it out again today.
- **Filled in from a goal.** `useGoalForm` gets `fromGoal(goal)`, which fills every value from a goal row. The
  follow-on fill-in (the `useFirst` on `earlierAnswer` in `NewGoal.tsx`, reached from `followOnAddress` in
  `NextSteps.tsx`) uses it, and keeps filling only what it fills now. The Change goal page uses all of it.
- **New goal does not change.** It uses the parts, and a person sees and does nothing new on it.

Paths: console/src/features/goals

## Tests

- `NewGoal.test.tsx` passes without changes.
- A step given a locked field shows its value, the lock and the sentence, and no input for it.
- A step whose every field is locked folds to a locked panel with no pencil.
- `fromGoal` fills each value from a goal row.
- A follow-on still fills only the repos, the tracker and its settings, the budget, allowed overage, parallel
  tasks, priority and autonomy. Its description still starts with "Follow on from".
- A source test fails a second copy of the locked sentence under `console/src/features/goals`.
