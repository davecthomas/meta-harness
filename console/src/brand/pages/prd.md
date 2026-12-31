# Meta-Harness Requirements
## Purpose

A control plane that turns goals into merged pull requests. An operator sets
a goal in the cloud console; the meta-harness takes the goal's labeled issues
across one or more repos as tasks, routes each task to a harness profile, a
model and a thinking level, runs the harness in an isolated per-run sandbox,
meters every model call, and records the outcome.

## Functional requirements

**Goals and planning**

- FR-1. Create, change, pause, resume and cancel goals through the REST API.
  A goal names its repos, its label, its modality (`fix`, `feature` or
  `new-system`), its latitude, `auto_merge`, its budget and its priority.
- FR-2. Turn each open issue with a goal's label in one of its repos into a
  task, with its acceptance checks and its `Depends on:` issues, and refuse
  an issue with no acceptance checks, saying why.
- FR-3. For `feature` and `new-system` goals, run a planning task that drafts
  issues, hold the plan for an operator's approval, and create the approved
  issues on the tracker.

**Task intake**

- FR-4. Accept tasks via `POST /v1/tasks`, idempotent on `external_ref`, and
  let a caller find its task by `external_ref`.
- FR-5. Validate the task schema: repo, task type, priority, title,
  description, acceptance checks, and optional paths, complexity, max tier,
  max USD and pin.
- FR-6. Report task state, routing decision, pull request URL, outcome and
  cost; stream run events; support cancel.

**Scheduling**

- FR-7. Admit queued tasks by priority, then age, while global run
  concurrency, the goal's budget and the task's dependencies allow it.
- FR-8. Lock the repo area (repo plus named top-level directories, or the
  whole repo when unscoped) so two runs never edit the same area.
- FR-9. Stop every running task, and admit none, while the kill switch is on.

**Routing**

- FR-10. Classify each task's tier with the ai-api-unified router in
  classify-only mode (`AiRouteClassifier`), which returns the tier's ordered
  harness-profile-and-model candidates and its thinking level, and calls no
  answering model.
- FR-11. Try a tier's candidates in order. A run that failed on
  infrastructure moves to the next candidate; a run that ended on a limit
  ends the task. When a tier is used up, escalate one tier up, never down.
- FR-12. Honor caller hints: `complexity: high` sets the floor, `max_tier`
  sets the ceiling, and `pin` runs one pair with no routing.
- FR-13. Cap a task's model spend across all its runs at its `max_usd`: each
  run's grant gets what the task has left.

**Execution**

