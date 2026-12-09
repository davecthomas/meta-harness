# Review a plan tries its next model

## Where things are

Each AI job has an ordered list of models on the AI models tab (`config/ai_models.py`). A run in a sandbox stays on
one model. When it cannot go on with that model, the run workflow starts it again on the next model it was given.
Plan a goal gives it the whole list (`planner/planning.py`, `pin=",".join(candidates)`).

Review a plan gives it one model: `plan_review.pick` returns the first reviewer whose model family is not the
planner's, and the review pins that one. When that model is down or out of quota, the review fails, though another
reviewer of another family is on the list.

## Change

The review pins every reviewer whose family is not the planner's, in the list's order, so the workflow tries the
next one as it does for planning. A reviewer of the planner's family is never tried. When no reviewer is left, the
review ends failed, as it does today, and the plan stays approvable.

Paths: src/meta_harness/planner/plan_review.py, tests/planner

## Tests

- A review whose first reviewer cannot go on runs on the next reviewer of another family.
- A reviewer of the planner's family is never pinned.
- With one reviewer of another family, the review pins that one alone.
