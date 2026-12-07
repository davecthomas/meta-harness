# 6. Tasks read related repos

Part of [Finding a goal's repos across an account or org](../repos-across-an-account.md). Needs part 1.

## Problem

A task reads only the repo it changes. A task that changes an API cannot read the client that calls it.

## What we want

- A draft may also name repos its task should read, such as the client of an API it changes. The planner chooses
  them from the goal's scope, or from the goal's repos before part 2.
- The operator can change the repos a draft reads, on the Plan page.
- A task changes one repo and opens one pull request, as now. It reads the repos its draft names for reading. The
  control plane clones them read-only beside the task's repo, and the prompt lists them. Muxxy publishes only the
  task's own repo.
- The Task page lists the repos the task could read.

This changes the run workflow (`run_service/workflows.py`), as part 1 does, so it follows part 1. It goes behind
`workflow.patched("task-reads-repos")`, with a recorded history.

## Pull requests

1. **Drafts name repos to read,** and the operator can change them on the Plan page.
2. **Tasks read them,** behind the patch, with the Task page's list.

## Checks

- A recorded replay history for `task-reads-repos`, beside the old ones.
- The zero-cost end-to-end check runs a task that reads a second local repo, and publishes only its own.
