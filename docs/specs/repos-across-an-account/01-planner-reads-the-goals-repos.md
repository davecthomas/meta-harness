# 1. The planner reads the goal's repos

Part of [Finding a goal's repos across an account or org](../repos-across-an-account.md). Needs no other part.

## Problem

- The planning run reads only the goal's first repo. The planner writes a plan that changes several repos without
  reading the others.
- An issue or a draft that names no repo goes to the goal's first repo, and nobody sees the choice.

## What we want

### The planner reads every starting point

- The planner reads the repos the goal points at: the goal's repos, a spec file's repo, the repos of the goal's
  issues, and repos its text names. Muxxy works them out from the goal and keeps no separate list.
- The control plane clones each one read-only, side by side, on its default branch. A planning task changes no repo
  and publishes nothing.
- When the planner needs a repo the goal lacks, the plan says so as a gap.

### What the plan says

- Each draft names the one repo it changes, one of the goal's repos.
- A draft's checks come from its repo's `AGENTS.md` or CI configuration. The planner writes them into the draft, as it
  writes checks today.
- No pull request spans repos. `depends_on` orders tasks across repos. The planner plans a change that must land in
  two repos as an ordered pair, the side that keeps working alone first.
- The plan lists the repos it changes, each with the planner's reason and its number of drafts.
- A plan that changes several repos groups its drafts by repo on the Plan page.
- The operator can change a draft's repo before approval, picked from the goal's repos.

### No silent first repo

Nothing puts an issue or a draft in the goal's first repo when it names none. Muxxy holds it, with a button that
picks its repo from the goal's repos, and records the pick on the issue's link. At Assertive and YOLO, Muxxy sets it
aside with the same button, and the goal finishes the rest.

| Need | Button | When |
|---|---|---|
| An issue or a draft names no repo | Pick its repo | Chill and Standard. Set aside at Assertive and YOLO |

## Pull requests

1. **No silent first repo.** The hold, its need and its button.
2. **Planning reads every starting point.** The read-only clones. It changes the run workflow, so it goes behind
   `workflow.patched("plan-reads-repos")`, with a recorded history.
3. **The plan names its repos.** Each draft's repo, the repo list with reasons, drafts grouped by repo, and a draft's
   repo changed before approval.

## Checks

- A recorded replay history for `plan-reads-repos`, beside the old ones.
- The zero-cost end-to-end check plans a goal over two local repos, and its plan names both.
- The principles tests ask the new need at Chill and Standard, and set it aside at Assertive and YOLO.
