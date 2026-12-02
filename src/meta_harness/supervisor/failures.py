"""Whether a task's failure was the task's or the system's, from the reason its workflow recorded.

A task fails for one of two kinds of reason. The work could not be done: the run changed nothing, hit its
turn limit, a setting is wrong, the review never came clean. Or the system let it down while the work was
fine: a worker restarted under it, a sandbox did not start, every model was unavailable, the code host did
not answer. The first kind needs a person. The second needs only another try, and nothing used to give it
one: a task that failed in an outage stayed failed after the outage ended.

`kind` reads the recorded reason and answers transient or permanent. It answers transient only for the
errors named here, each one a failure of the control plane or of something it depends on; anything it does
not recognize is permanent, so an unknown failure waits for a person rather than being run again and again.

Two more readings tell the kinds of system failure apart, since they are handled differently. `outside` names
the outside system the reason points to (meta_harness/outside.py): while that system is down the task waits for
it, asks nobody and is not retried into it. `permission` names what only a person can give (a GitHub
connection, a model key, the GitHub App's access): no model and no retry supplies it, so the person is asked
for it at every level of autonomy.
"""

import re

from meta_harness import outside as systems

TRANSIENT = "transient"
PERMANENT = "permanent"

# Each names a way the system, not the task, failed. They are the error types and end reasons the run service
# records (run_service/workflows.py, activities.py), and the words of the code host's and Temporal's errors.
_TRANSIENT = re.compile(
    "|".join(
        [
            # The worker stopped under the run: a deploy restarts it on every merge.
            r"WorkerShutdown",
            r"worker shutdown",
            # The per-run sandbox, the harness server in it, or the HTTP Gateway did not answer.
            r"SandboxUnavailable",
            r"HarnessUnavailable",
            r"GatewayUnavailable",
            r"PlannerUnavailable",
            r"BudgetUnavailable",
            # A run that ended on the model provider's, the harness's or the server's error.
            r"\((?:model_error|harness_error|server_shutdown)\)",
            r"every candidate failed",
            r"none of the \d+ attempts finished",
            # An activity that timed out or lost its heartbeat, which a restart or an outage does.
            r"TimeoutError",
            r"heartbeat timeout",
            r"activity (?:task )?timed out",
            # The code host or another service answering 5xx, limiting the rate, or not answering.
            r"answered 5\d\d",
            r"\b50[0234]\b.*(?:GitHub|Gateway|code host)",
            r"(?:GitHub|code host).*\b50[0234]\b",
            r"rate limit",
            r"is unreachable",
            r"Connection (?:refused|reset)",
            r"timed out",
        ]
    ),
    re.IGNORECASE,
)
# A reason that names one of these is the task's own, whatever else it says: retrying spends and changes nothing.
_PERMANENT = re.compile(
    "|".join(
        [
            r"HarnessConfigError",
            r"spend limit",
            r"\((?:max_turns|turn_limit|max_minutes|time_limit|spend_limit)\)",
            r"pi changed nothing",
            r"fix rounds",
            # The code host refuses a workflow file pushed by the App, every time.
            r"may not change a workflow file",
            r"nobody approved its change",
            r"too long for a person to approve",
            r"nobody to ask, so nothing was pushed",
            r"without `workflows` permission",
        ]
    ),
    re.IGNORECASE,
)


# A review loop that ended with its review clean and only a conflict with its base in the way, which the
# workflow records as "review round N ... came back clean ..., but the pull request conflicts with its base".
_CLEAN_BLOCKED = re.compile(r"came back clean.*conflicts with its base", re.IGNORECASE | re.DOTALL)


# A run that stopped at its harness profile's turn or time limit before it finished: the work was larger than one
# run, which a stronger model does not change once the strongest has tried.
_OUT_OF_RUN = re.compile(r"\((?:max_turns|turn_limit|max_minutes|time_limit)\)", re.IGNORECASE)


def out_of_run(reason: str | None) -> bool:
    """Whether the task's run stopped at its turn or time limit before it finished."""
    return bool(_OUT_OF_RUN.search(reason or ""))


def clean_blocked(reason: str | None) -> bool:
    """Whether an unresolved review loop ended clean, kept from merging only by a conflict with its base:
    nothing in the review is left to fix, so a stronger model has nothing to try."""
    return bool(_CLEAN_BLOCKED.search(reason or ""))


# A merge the code host refused only because a required check on the head had not finished: the merge was asked
# for a moment too early, usually just after the base was brought in and the checks started over.
# The workflow's own words for it (run_service/workflows.py, _refused) come second, and the words for required
# checks that never started third: the Task Manager judges those by its own read of the checks.
_CHECK_RUNNING = re.compile(
    r"Required status check .{0,200}? is (?:in progress|expected|queued|pending)"
    r"|once its required checks finish"
    r"|once GitHub runs its required checks",
    re.IGNORECASE,
)


def merge_waits_on_checks(reason: str | None) -> bool:
    """Whether the task's merge was refused because a required check was still running. Nothing about the task
    was wrong, and the merge goes through once the check has reported."""
    return bool(_CHECK_RUNNING.search(reason or ""))


# A run the worker's own restart interrupted: a deploy restarts the worker on every merge.
_RESTART = re.compile(r"WorkerShutdown|worker shutdown", re.IGNORECASE)


def restart(reason: str | None) -> bool:
    """Whether the task failed because the worker under it restarted. That is the control plane's doing, on
    every deploy, so a retry after it is not one of the task's own tries."""
    return bool(_RESTART.search(reason or "")) and not _PERMANENT.search(reason or "")


# What only a person can give, by the words of the failure that lacked it (acting.py, github_app.py,
# run_service/activities.py NoModelKey, planner/user_keys_api.py).
PERMISSIONS = ("github_connection", "model_key", "github_app")
_PERMISSION: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "github_connection",
        re.compile(
            r"no longer accepts .{0,120}?connection|no working GitHub connection|Connect GitHub again"
            r"|has not connected GitHub",
            re.IGNORECASE,
        ),
    ),
    ("model_key", re.compile(r"NoModelKey|has set no model key|Add a model key|NoKeys", re.IGNORECASE)),
    (
        "github_app",
        re.compile(
            r"no GitHub App for|cannot read the GitHub App key|GitHub App .{0,80}?is not installed"
            r"|Resource not accessible by integration|installation .{0,80}?(?:not found|suspended)"
            r"|/installation answered 40[34]",
            re.IGNORECASE,
        ),
    ),
)


def permission(reason: str | None) -> str | None:
    """What only a person can give that the failure lacked (PERMISSIONS), or None. A stronger model and another
    try both fail the same way without it."""
    text = reason or ""
    for name, pattern in _PERMISSION:
        if pattern.search(text):
            return name
    return None


def outside(reason: str | None) -> str | None:
    """The id of the outside system the failure names (meta_harness/outside.py), or None when the failure was
    the task's own, a person's permission, or Muxxy's own restart."""
    text = reason or ""
    if not text or permission(text):
        return None
    found = systems.classify(text)
    if found is None:
        return None
    marked = "(outside_system " in text
    return found.id if marked or not _PERMANENT.search(text) else None


def known(reason: str | None) -> bool:
    """Whether the rules here can tell the reason's kind: it names a failure of either kind."""
    text = reason or ""
    return bool(permission(text) or outside(text) or _PERMANENT.search(text) or _TRANSIENT.search(text))


def kind(reason: str | None) -> str:
    """transient when the recorded reason names a failure of the system, else permanent. What lacks a person's
    permission is permanent: only that person changes it."""
    text = reason or ""
    if not text or permission(text):
        return PERMANENT
    if outside(text):
        return TRANSIENT
    if _PERMANENT.search(text):
        return PERMANENT
    return TRANSIENT if _TRANSIENT.search(text) else PERMANENT
