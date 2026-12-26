# The words that send a person to "Add issues" name Change goal

## Why

A person picks a goal's issues on the Change goal page, in step 3, with the Pick issues button. Four messages still
tell them to use "Add issues", and no button has that name. A person who reads one looks for a button that isn't
there.

## What we want

Each message names the button that exists:

- **A goal with no issues** (`console/src/features/goals/noTasks.tsx`). The Work tab and the left pane both show it.
  - With a label: "No issues yet. Label an open issue <label> in one of the goal's repos, or press Change goal and
    pick issues."
  - Without one: "No issues yet. Press Change goal and pick issues."
- **Start on a goal with nothing to plan** (`src/meta_harness/planner/service.py`, the refusal that begins "the goal
  has no open issue to plan yet").
  - With a label: "the goal has no open issue to plan yet. Label an open issue `<label>` in its repos, or press
    Change goal and pick issues. Then start it again"
  - Without one: "the goal has no open issue to plan yet. Press Change goal and pick issues, then start it again"
- **Help on approving a plan** (`console/src/features/help/topics.ts`). The last sentence reads: "An issue you pick in
  Change goal counts as approved."
- **Help on a goal's page** (the same file). The term "Add issues" becomes "Change goal", and it reads: "Opens the
  goal's steps, filled in. In step 3, press Pick issues to choose issues by hand."

Paths: console/src/features/goals/noTasks.tsx, console/src/features/help/topics.ts,
console/src/components/NavTree.test.tsx, src/meta_harness/planner/service.py, tests/planner

## Tests

- The left pane's test for a goal with no issues (`NavTree.test.tsx`) reads the new sentence.
- Starting a paused goal with no open issue is refused with the new words, with a label and without one.
- No text a person reads in `console/src` or `src/meta_harness` says "with Add issues".
