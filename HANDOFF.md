# Handoff, Dec 11, 2026, 5:25 AM Central

This file lives on the `handoff-2026-12-11` branch only. Never merge it into main. Docs on main never list unbuilt work.

The owner's session ended partway through a long run of work. Another session picks it up from here. Read AGENTS.md first, then this file. Issues are named by their tracker titles; search the tracker for a title to find the issue. The owner's local notes (`pending-work-2026-12-10.md` in Claude's memory folder for this repo) map each title to its key.

## What the owner asked for, in order

1. Fix every issue labeled `muxxy-task-fail`, in the right order. **Mostly done; the queue below is what is left.**
2. Fix the remaining issues from the goal "move console to unified data and feedback patterns". **Done.** The goals folder finished last, in PR #1383 through PR #1391.
3. Fix the still-relevant `muxxy-bug` issues. **Done**: none are open.
4. Then do a systematic review of the task-failure area (`muxxy-task-fail`) and the console data and feedback area (`muxxy-console-feedback`). Look for gaps in code reuse and architecture, and for bugs. Prioritize what you find, file it, and fix it. **Not started.** The inventory below is where to begin.

The owner said "Don't stop, keep going." Work the queue without asking at each step, merge your own pull requests once checks pass, and report a status table about every 30 minutes.

## State right now

- Main is at `98f70055`. Main's checks and the deploy are green through `35dd0c2b`; check them for `98f70055` before you build on it.
- No pull request is open.
- No lane agent is running.

## Merged tonight (all Done in Jira)

| What | PR |
|---|---|
| The type ratchet runs in a job of its own; the coverage job gets 25 minutes | PR #1371 |
| The end-to-end check restarts the worker under three running runs, and each re-attaches | PR #1370 |
| A run that needs unmerged work records its own cause and asks nobody | PR #1382 |
| A run that ends on the model gateway's or provider's failure counts toward that system's outage | PR #1389 |
| A person can split an issue whose task ran out of turns after Muxxy's split tries are used | PR #1390 |
| A cancel that arrives as a run ends on its own stops and counts the run | PR #1388 |
| The goals folder reads and sends through the console store | PR #1383, #1385, #1386, #1387, #1391 |
| At YOLO, Muxxy takes a stopped task's first move itself | PR #1381 |
| A goal standing still asks "Decide on stuck issues" | PR #1380 |
| A failed task's card names its cause and its move | PR #1379 |
| attempt_finished v2 adds the `paused` decision | PR #1378 |
| A fix run gets main's log for checks that also fail on main | PR #1367 |

Muxxy itself merged PR #1384 (System health); Muxxy handles that issue.

## The queue: open `muxxy-task-fail` issues

All are in Ready for Development, each with one label, `muxxy-task-fail`. Read each issue for its Fix, Checks and Paths. Short names in brackets are used below.

| Issue title | Paths | Runs after |
|---|---|---|
| [ended outside] A running task whose pull request merged or closed on GitHub ends as merged or closed. Six tasks of the paused goal "Issues labeled muxxy-bug" show running today because of this. | supervisor, tests/supervisor, design doc | nothing |
| [one cause] A failed task's cause reads the same on its card, the Task Manager panel and the needs list (`said.failure` falls back to `STOPS[""]` for an unmatched kind) | said.py, tests | nothing |
| [split button] The goal page shows Split on an issue whose task ran out of turns (`HeldActions` in `console/src/features/goals/sizing.tsx` checks `!task_id`) | sizing.tsx | nothing now |
| [clock race] Console tests whose fake clock also moves with real time fail now and then (`shouldAdvanceTime`, 8 uses in 4 files) | console/src | nothing now |
| [main's checks] A pull request that fails only main's checks waits for main to turn green, with no fix run | run_service/workflows.py, tests/run_service, design doc | nothing |
| [rerun after merge] A task that stopped for unmerged work runs again by itself once that work merges | supervisor, tests/supervisor | [ended outside] (same files) |
| [kept run] A retry after Muxxy's side failed goes on from the kept run on the same model | run_service, supervisor, tests, design doc | [main's checks] and [rerun after merge] (same files) |

Suggested lanes, with disjoint paths running in parallel:

- **Console lane:** [split button], then [clock race].
- **Words lane:** [one cause].
- **Supervisor lane:** [ended outside], then [rerun after merge].
- **Workflow lane:** [main's checks], then [kept run] once the supervisor lane is done.

[main's checks] and [kept run] change workflow code. Each change goes behind `workflow.patched`, with a recorded history of the new path (AGENTS.md).

## Next steps for Muxxy: which label, which spec

A spec still in `docs/specs/` is unbuilt by the owner's rule: a built spec is deleted. Check the code before trusting that, since a spec may be partly built.

**Labels, in order:**

1. `muxxy-task-fail`: the seven issues in the queue above. Either build them by hand in the lanes above, or start a goal that watches this label. No goal watches it today. The owner said earlier they did not trust Muxxy with these, so ask before handing them to a goal.
2. `muxxy-console-feedback`: file follow-up 1 below under it, then build it or let a goal take it.
3. `muxxy-sysadmin-system-health`: Muxxy's own System health issues. Muxxy already handles these; leave them alone.
4. `muxxy-bug`: none open. Its goal, "Issues labeled muxxy-bug", stays paused; don't resume it.

**Specs, ranked (smallest and most finished first):**

| Spec | Size | Last changed | Recommendation |
|---|---|---|---|
| `watch-a-label.md`: a goal that watches a label | 279 lines | Dec 10 | First. It is the newest and the label workflow above depends on it. Check how much is built. |
| `console-feedback.md`: quick feedback across the console | 381 lines | Dec 9 | Most of it shipped through the console store work tonight. Check what is left and delete the spec if nothing is. |
| `system-health-spend-limit.md`: System health's monthly cap as a spend limit | 33 lines | Dec 8 | Small; one issue. Good for Muxxy. |
| `ai-models.md`: Review a plan tries its next model | 25 lines | Dec 8 | Small; one issue. Good for Muxxy. |
| `plan-tasks-by-repo.md`: a plan's tasks grouped by repo, with spend | 25 lines | Dec 8 | Small; one issue. Good for Muxxy. |
| `goal-safety.md` and `goal-safety-score.md`: score a goal's plan for safety | 200 and 61 lines | Nov 29 | Two specs on one feature. Merge them into one before building. |
| `context-compaction.md`: long runs keep their task through compaction | 81 lines | Nov 29 | Medium. Worth it for task failures from runs that run out of context. |
| `task-evals.md`: task evals from human ratings | 206 lines | Dec 7 | Large; after the above. |
| `voice.md`: running Muxxy by voice | 201 lines | Dec 8 | Large; last. |

To hand a spec to Muxxy: split it into issues that one pull request each can finish, give each one label of a goal that watches it, and add `Paths:`, `Depends on:` and `Repo:` lines as the queue's issues have.

## Follow-ups found tonight, not yet filed in Jira

File each as one issue that one pull request can finish, with one label, before building.

1. **Old console signals still sent.** `console/src/features/goals/goalSync.ts` still sends `goalChanged` and `workChanged` through `changes.ts` `heard()`, and no page listens now. `notMoved` in `console/src/client.ts` has no callers. One small PR removes both, along with the `goalSync.ts` exemption in `data.test.tsx`. Label: `muxxy-console-feedback`.
2. **A deploy uses up one of a run's three tries.** When a deploy stops the worker, Temporal retries the run activity itself, and that retry counts against its limit of three. The workflow's own take-up-again code, which allows five restarts, runs only once those are gone. A run that sits through three deploys has spent its Temporal tries. Found while building the end-to-end restart check (PR #1370). Label: `muxxy-task-fail`.
3. **Stuck-goal detection runs only when something reads `GET /v1/needs`.** It logs as a side effect of that read, and a planner restart resets its 15-minute clock. It belongs in a `passes.every` pass. From the PR #1380 review.
4. **Two console fixtures still hold the old failure sentence:** `console/src/features/tasks/TaskFailure.test.tsx:14` and `TaskPage.test.tsx:21`. Fold this into [one cause] if it fits.

## Inventory for the systematic review (item 4 above)

- Circular import between `planner.sweep` and the supervisor's goal moves (from PR #1308). `tests/supervisor/test_remedies.py` and `test_loop.py` fail when run alone.
- Local test database names (`mh_test_gwN`) are shared across worktrees, so two lanes running tests at once collide.
- Flaky tests: `tests/planner/test_draft_sizes.py:269`, and `test_dismissing_another_gap_keeps_the_fix_and_accepting_it_leaves_the_dismissed_gap_out`. The `test_workflow.py:408` flake was a real race, fixed in PR #1388. New tonight: `tests/planner/test_narratives.py:208` failed twice on PR #1388 ("number 3" where it expected "number 2", with "cannot join current thread") and passed on rerun.
- Control plane tests once stalled at 97% and hit the job's 10-minute limit. Add a per-test timeout (pytest-timeout) so a hang names its test.
- The console's wait line and `said.py` say "is changing the same files" for a task that waits on an open pull request. The wording is wrong for that case.
- [ended outside] above: tasks merged outside Muxxy stay running.
- [clock race] above: console tests that race real time.
- [one cause] above: the cause sentence disagrees between card and panel.
- Possible false alarm from the model outage change (PR #1389): a single task whose request makes the gateway answer 500 three times in 5 minutes marks the gateway down. Admission then holds new runs until another run's model answers, or about 5 minutes pass.

## Decisions waiting on the owner

- **Merge queue.** The owner said yes, but GitHub refused it: merge queues need an organization-owned repo, and this one is owned by a personal account. A disabled test rule came back HTTP 422 "Invalid rule 'merge_queue'"; nothing changed. The recommendation is to create a free organization and transfer the repo, not to convert the personal account, which is one-way and drops its sign-in, tokens and app installs. First confirm on a throwaway public repo in a free organization that the merge queue works there; GitHub's pages don't say. The transfer itself needs the owner's yes. After a move, update the deploy's cloud access, Muxxy's repo setting and the git remotes. The CI workflows also need a `merge_group` trigger, and Muxxy's own merge step must enqueue.
- **Why it matters:** nearly every pull request edits `docs/technical-design.md`. The rule "main changed your files since your checks ran, so merge main and run them again" sent PR #1371 back seven times tonight, and PR #1389 back five.
- Two earlier recommendations still have no answer: sizing should count files, and the reviewer should be picked by task size.

## Rules the owner set (short form; the full set is in AGENTS.md and the owner's own notes)

- Branch plus pull request, never a commit to main. Branch names start with the Jira key. Pull request titles carry a kind prefix (`fix/<name>:`, `feat/<name>:`, `ci`, `docs`, `test`, `chore`). Public text (pull request bodies, docs, code comments) never names the Jira project or a Jira key.
- Merge with `gh pr merge N --squash --subject "<PR title> (#N)"`. Merge only when no check failed or was canceled, required or not. Also check that main has not changed your files since the checks ran: take `git merge-base origin/<branch> origin/main` and diff it against `origin/main` over your files. If main changed them, merge main, push, and wait again.
- After a merge: confirm main's checks and the deploy are green, move the issue to Done, and remove the worktree.
- Jira: transition 5 is Ready for Development, 7 is In Code Review, 4 is Done. Use one label per issue, and never a second; leave `ai:muxxy` alone. Never give an issue a label a running goal watches unless the owner asks. File anything not finished in the same turn.
- Every status is a markdown table (Work, PR, State) in plain words, with a Labels column read live from Jira on any table of issues. Times are in US Central. Name goals by name, not by ID.
- Don't resume the paused goals "Issues labeled muxxy-bug" (g-6fada2ddd0f6), g-bfd04cf498a5 or g-073fb2a27c1c.
- Change production only through Muxxy's API or console, never the database. The owner does every sign-in: gcloud and the Muxxy console session both expired during the night.
- Never `git stash` and never force push. Run only the tests of what you changed locally: several lanes share one local Postgres, and CI runs the whole suite.
- Every user-facing string, pull request body and Jira text goes through the speak-simply and no-ai-slop2 skills.
- Commits end with the session's `Co-Authored-By` and `Claude-Session` lines. Pull request bodies end with the Claude Code line.

## Housekeeping

- `.claude/worktrees/` holds about 80 old worktrees, many marked locked by the agent harness. The ones on merged branches can go: `git worktree remove --force <path>`, then `git branch -D <branch>` once `git branch -r --contains` or the merged pull request confirms the branch merged. Check that nothing is uncommitted first.
- The main folder is on main at `98f70055`, clean.
