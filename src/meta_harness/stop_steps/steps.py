"""Each step a stopped task may take next: what it changes, who may press it, where its run starts and the request that
does it (docs/specs/actions-that-fix-the-cause.md, Steps).

A step says nothing about when it helps. That is the table's (stop_steps/table.py) and decide's. The names of the steps
are also what a stop's record says answered it (stop_steps/stops.py). This module imports nothing of Muxxy.
"""

from collections.abc import Iterable
from dataclasses import dataclass

# Who may press a step. A person is whoever may change the task's goal.
PERSON, SYSADMIN, MUXXY = "person", "sysadmin", "muxxy"

# Where the run a step starts goes on from. The work goes on at the pull request when the task has one.
WORK, PULL_REQUEST, BASE = "work", "pull_request", "base"

# The requests of the Task API that send a task back (tasks/service.py). Several steps are one request, which says no
# step yet: HIGH is a retry with `complexity: high`, and MORE one with a higher limit.
RETRY, HIGH, MORE, MERGES, RESTART, REVIEW = "retry", "high", "more", "merge", "restart", "review"

# What a run is for, as the run service names it (run_service/workflows.py `_need`).
CODING, REVIEWING, FIXING = KINDS = "task", "review", "fix"

RUN_AGAIN, RUN_FROM_START, STRONGER = "run_again", "run_from_start", "stronger"
REVIEW_AGAIN, FIX_STRONGER, MERGE = "review_again", "fix_stronger", "merge"
SPEND_MORE, START_OVER = "spend_more", "start_over"
RUN_NEW_TEXT, SPLIT, EDIT_ISSUE, SPEND_AGAIN = "run_new_text", "split", "edit_issue", "spend_again"
OPEN_GOAL, RAISE_GOAL_BUDGET = "open_goal", "raise_goal_budget"
ADD_MODEL_KEY, RECONNECT_GITHUB, INSTALL_APP = "add_model_key", "reconnect_github", "install_app"
ALLOW_IN_SANDBOX, RAISE_DISK, MAKE_MUXXY_DEV = "allow_in_sandbox", "raise_disk", "make_muxxy_dev"
OPEN_SETTING, SETTING_FIXED = "open_setting", "setting_fixed"
FIX_AGAIN, RERUN_CHECK, ASK_AGAIN = "fix_again", "rerun_check", "ask_again"
FIND_CHANGE, END_MERGED = "find_change", "end_merged"
RESOLVE_AND_MERGE, MERGE_AS_IS = "resolve_and_merge", "merge_as_is"
OPEN_PULL_REQUEST, REOPEN_PULL_REQUEST = "open_pull_request", "reopen_pull_request"


@dataclass(frozen=True)
class Step:
    """One step. label: its button, "" for one only Muxxy takes, with {usd} for an amount of the task's own. starts: where
    the run it starts goes on from, "" when pressing it starts no run of this task. request: the Task API's request it is
    sent as, "" for one that opens a page or is Muxxy's own."""

    label: str
    starts: str = ""
    request: str = ""
    by: str = PERSON


STEPS: dict[str, Step] = {
    RUN_AGAIN: Step("Run again", WORK, RETRY),
    RUN_FROM_START: Step("Run again from the start", BASE, RETRY),
    STRONGER: Step("Run on a stronger model", BASE, HIGH),
    SPLIT: Step("Split into smaller issues"),
    EDIT_ISSUE: Step("Edit the issue"),
    RUN_NEW_TEXT: Step("Run again with the new text", BASE, RETRY),
    SPEND_AGAIN: Step("Run again with another {usd}", WORK, RETRY),
    SPEND_MORE: Step("Run again with up to {usd}", WORK, MORE),
    OPEN_GOAL: Step("Open the goal"),
    RAISE_GOAL_BUDGET: Step("Raise the goal's budget"),
    ADD_MODEL_KEY: Step("Add a model key"),
    RECONNECT_GITHUB: Step("Reconnect GitHub"),
    INSTALL_APP: Step("Open the GitHub App", by=SYSADMIN),
    ALLOW_IN_SANDBOX: Step("Allow it in the task sandbox", by=SYSADMIN),
    RAISE_DISK: Step("Raise Disk per run", by=SYSADMIN),
    MAKE_MUXXY_DEV: Step("Make the owner a Muxxy dev", by=SYSADMIN),
    OPEN_SETTING: Step("Open the setting", by=SYSADMIN),
    SETTING_FIXED: Step("It's fixed, run it again", WORK, RETRY, SYSADMIN),
    FIX_STRONGER: Step("Fix it with a stronger model", PULL_REQUEST, HIGH),
    FIX_AGAIN: Step("Try another set of fixes", PULL_REQUEST, RETRY),
    REVIEW_AGAIN: Step("Review it again", PULL_REQUEST, RETRY),
    RERUN_CHECK: Step("Run the check again", PULL_REQUEST, RETRY),
    ASK_AGAIN: Step("Ask for approval again", WORK, RETRY),
    FIND_CHANGE: Step("", by=MUXXY),
    END_MERGED: Step("", by=MUXXY),
    RESOLVE_AND_MERGE: Step("Resolve the conflict and merge", PULL_REQUEST, MERGES),
    MERGE: Step("Merge the pull request", PULL_REQUEST, MERGES),
    MERGE_AS_IS: Step("Merge as it is", PULL_REQUEST, MERGES),
    OPEN_PULL_REQUEST: Step("Open the pull request"),
    REOPEN_PULL_REQUEST: Step("Reopen the pull request", PULL_REQUEST),
    START_OVER: Step("Start over", BASE, RESTART),
}


def starts(step: str) -> bool:
    """Whether the step starts a run of the task, so it costs money and needs what a run needs."""
    return bool(STEPS[step].starts)


def runs(step: str, has_pull: bool) -> tuple[str, ...]:
    """The kinds of run the step begins with, which its goal needs room for. A pull request is reviewed again before a
    model fixes it. A merge may run none, and still needs what a goal must have left to start any task."""
    if step in (MERGE, MERGE_AS_IS):
        return ()
    if step == RESOLVE_AND_MERGE:
        return (FIXING,)
    if step in (FIX_AGAIN, FIX_STRONGER):
        return (REVIEWING, FIXING)
    return (REVIEWING,) if has_pull and STEPS[step].starts != BASE else (CODING,)


def request_of(action: str, complexity: str | None = None, more: bool = False) -> str:
    """The request a send-back is, by what was asked of the Task API. more: it raises the task's limit."""
    if complexity == "high":
        return HIGH
    if action in (MERGES, RESTART, REVIEW):
        return action
    return MORE if more else RETRY


def among(request: str, offered: Iterable[str]) -> bool:
    """Whether one of the offered steps is sent as this request. A request names no step, so it is taken as offered when
    any step it may be is. It is never the press that says a setting is fixed, since a retry says no such thing. REVIEW
    sends a pull request back through its checks, its review and its fixes, which is how the Task Manager retries one and
    resolves its conflict."""
    return any(_may_be(request, step) for step in offered)


def _may_be(request: str, step: str) -> bool:
    if step == SETTING_FIXED:
        return False
    if request == REVIEW:
        return STEPS[step].request == RETRY or step == RESOLVE_AND_MERGE
    return STEPS[step].request == request
