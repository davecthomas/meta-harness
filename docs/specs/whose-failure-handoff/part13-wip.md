# Part 13: work in progress on branch VL-16183-pages-say-stopped

Commit `6f91cb19` (pushed, no pull request), on main `836b3d9d`. It does not include PR #1694. Unreviewed, and no test was run on it: only ruff. Its message, as the builder wrote it:

    wip(VL-16183-pages-say-stopped): unfinished, not reviewed, do not merge
    
    Done (server side only; nothing run but ruff):
    - src/meta_harness/said.py: check_stopped(stop, reason, limit_seconds), one sentence for a stopped check's own row ("Stopped at its 10-minute time limit." / "Stopped before it finished: <why>."), from CHECK_WORDS (decision 1).
    - src/meta_harness/code_hosts/base.py: CheckRun.of_details builds a CheckRun from a check_details dict, so the route sums checks with checks_state (decision 2).
    - src/meta_harness/code_hosts/github.py: merge_check_as_judged's `replaced` also carries ended, stop, reason, limit_seconds; `conclusion` kept for console pages loaded before the change, docstrings say so (decision 1).
    - src/meta_harness/run_service/base_failures.py: state_with(checks, whose), the pure part of state_of; state_of calls it (decision 2).
    - src/meta_harness/planner/service.py: _stop_said(check) serves `said` on each check and on `replaced`; GET /v1/pulls/{task_id}/checks takes its state from checks_state plus base_failures.state_with, lists `stopped` apart from `failed`, counts `passed` as checks that ended passed; last_deploy says "stopped" for a stop (decisions 1, 2).
    
    Not done:
    - 1: console Checks.tsx still reads `conclusion`; badge from `ended`, the served `said` line, the replaced note from `replaced.ended`/`said`; api.ts types; tests/test_check_endings.py extended to console/src with the console_source mark.
    - 2: PullChecks.state "stopped" and `stopped` list in console api.ts; checksLine "stopped: ..."; TaskPage tab label "Checks (stopped)"; repos api.ts and ReposPage words for a deploy that stopped.
    - 3: progress.pull_request_view passing `replaced` through; console IssueProgress state "stopped" | "replaced"; GoalBoard badge colors; board.py serving a flag in place of GoalBoard's regex.
    - Added item: board places a task waiting for its repo's time limit (check_limit_low/raising) as waiting on Muxxy, with the Task Manager's sentence (planned actions.waits_on_muxxy).
    - 4: console/src/features/config/remedies.ts rerun_checks text.
    - 5: confirming tests for tasks/performance.py and planner/lessons.py (no code change expected).
    - 6: the search list of every place that shows a check's state (console/src done in notes, src/meta_harness/planner not finished).
    - 7: `fixable` served on every fix_base need (planner/actions.py for_bases); needActions.tsx Fix it only when fixable; needCommands.ts firstButton; fixtures in needCommands/SetAside/WorkReport tests.
    - Every test the brief lists (Checks.test.tsx, GoalBoard.test.tsx, server tests for the route, pull_request_view v1/v2, said sentence); docs/technical-design.md updates; speak-simply and no-ai-slop2 runs on the new sentences.
    
    Known broken or untested:
    - No test was run on this commit. tests/planner/test_planner.py's checks tests are expected to fail: the route now answers "pending" while any check runs, where it answered "failed" as soon as one failed (test_a_tasks_checks_are_listed... merged case is fine; any early-failure case is not). Decide whether an early failure keeps state "failed" before the last check ends, as the old route did; the planned fix is `if failed: state = "failed"` after the whose step.
    - Whose.caused is sorted, so `failed` on a pull request head is now in name order, not the code host's order.
    - The console does not read `stopped` or `said` yet, so the new fields show nowhere.
    - said.check_stopped's two sentences have not been through speak-simply or no-ai-slop2.
    

The builder's correction after committing: the existing checks tests in `tests/planner/test_planner.py` (about lines 1759 to 1993) end every check before they assert a failed state, so they may still pass. No test covers a failure while other checks still run. Whether the route keeps answering "failed" as soon as one check fails, before the rest end, is not decided yet.

Before finishing it: rebase on main (PR #1694 changes `said.py` too), then follow `pr9b-brief.md` for what is not done.
