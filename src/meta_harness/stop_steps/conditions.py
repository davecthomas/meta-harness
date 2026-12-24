"""What stands in a stopped task's way, and whether it still does (docs/specs/actions-that-fix-the-cause.md,
Conditions).

A condition is judged against the stop that stands. `state` answers HOLDS, OVER or UNREADABLE, from what Muxxy has
recorded: the stop itself says that the condition held, and it holds until a record since then says otherwise. No
condition reads GitHub, a tracker or a provider: the Task Manager asks GitHub on its pass and saves what it said
(stop_steps/waiting.py). What Muxxy cannot read is UNREADABLE and never OVER.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from meta_harness.stop_steps import steps

if TYPE_CHECKING:
    from meta_harness.stop_steps.facts import Facts
    from meta_harness.stop_steps.stops import Stop

HOLDS, OVER, UNREADABLE = "holds", "over", "unreadable"

NOTHING, SYSTEM_DOWN, CHANGE_NOT_MERGED = "nothing", "system_down", "change_not_merged"
CHECK_LIMIT_LOW, CHECK_FAILING, CONFLICT = "check_limit_low", "check_failing", "conflict"
TOO_BIG, ISSUE_TEXT, DISK_FULL = "too_big", "issue_text", "disk_full"
NO_MODEL_KEY, NO_GITHUB, APP_MISSING = "no_model_key", "no_github", "app_missing"
SANDBOX_REFUSES, NOT_A_MUXXY_DEV = "sandbox_refuses", "not_a_muxxy_dev"
SETTING_WRONG, MUXXY_FAILED = "setting_wrong", "muxxy_failed"
MONEY_TASK, MONEY_GOAL = "money_task", "money_goal"
FINDINGS, FIX_UNFINISHED = "findings", "fix_unfinished"
PULL_CLOSED, MERGED = "pull_closed", "merged"
# A person decides on the pull request, by today's rules until part 8 moves them here.
HELD = "held"

Check = Callable[["Stop", "Facts"], str]


@dataclass(frozen=True)
class Condition:
    """One condition. check: whether it still holds. steps: those that act on it. words: whether an edit of the issue
    can change it."""

    check: Check
    steps: tuple[str, ...]
    words: bool = False


def _when(name: str, over: Callable[["Facts"], bool]) -> Check:
    """A condition that is over once a fact says so. name: the fact's (facts.Facts.unread): one that could not be read
    leaves the condition unreadable."""

    def check(_stop: "Stop", facts: "Facts") -> str:
        if name in facts.unread:
            return UNREADABLE
        return OVER if over(facts) else HOLDS

    return check


def _over(_stop: "Stop", _facts: "Facts") -> str:
    return OVER


def _holds(_stop: "Stop", _facts: "Facts") -> str:
    """Only a person ends it, and what they do starts the task: nothing Muxxy records ends it before that."""
    return HOLDS


def _unless_answered(_stop: "Stop", facts: "Facts") -> str:
    """It stands until GitHub said since the stop that it does not. What the Task Manager could not ask changes nothing:
    the person's step stays."""
    return OVER if facts.answered_over else HOLDS


def _fixed(stop: "Stop", _facts: "Facts") -> str:
    return OVER if stop.fixed_at is not None else HOLDS


def _change(_stop: "Stop", facts: "Facts") -> str:
    """An issue that makes the change holds it until that issue closes. The default branch counts only once the planner
    has looked for such an issue and found none, so an unrelated merge never pays for a run that stops the same way."""
    if "change" in facts.unread:
        return UNREADABLE
    change = facts.change
    if change.waits:
        return HOLDS
    return OVER if change.closed or (not change.looks and change.merged) else HOLDS


def _disk(stop: "Stop", facts: "Facts") -> str:
    given = [int(limits["disk_gb"]) for limits in stop.limits.values() if limits.get("disk_gb")]
    if "disk" in facts.unread or not given:
        return UNREADABLE
    return OVER if facts.disk_gb > max(given) else HOLDS


_system = _when("systems", lambda facts: not facts.system_down)
# Only GitHub says these, and only the Task Manager asks it. Nothing says them until it has (facts.with_answer).
_asked = _when("answer", lambda facts: facts.answered_over)
_key = _when("key", lambda facts: facts.has_key)
_github = _when("github", lambda facts: facts.has_github)
_dev = _when("dev", lambda facts: facts.muxxy_dev)
_room = _when("room", lambda facts: facts.room_for(steps.RUN_AGAIN))
# A review of the code can have passed at the commit whose security review did not.
_reviewed = _when("reviews", lambda facts: facts.review_passed and not facts.insecure)
_checks = _when("reviews", lambda facts: facts.checks_passed)


CONDITIONS: dict[str, Condition] = {
    NOTHING: Condition(_over, (steps.RUN_AGAIN, steps.REVIEW_AGAIN, steps.ASK_AGAIN)),
    SYSTEM_DOWN: Condition(_system, (steps.RUN_AGAIN, steps.RERUN_CHECK)),
    CHANGE_NOT_MERGED: Condition(
        _change,
        (steps.FIND_CHANGE, steps.RUN_AGAIN, steps.REVIEW_AGAIN, steps.EDIT_ISSUE, steps.RUN_NEW_TEXT, steps.OPEN_GOAL),
        words=True,
    ),
    CHECK_LIMIT_LOW: Condition(_asked, (steps.RERUN_CHECK,)),
    TOO_BIG: Condition(_holds, (steps.STRONGER, steps.SPLIT, steps.EDIT_ISSUE, steps.RUN_NEW_TEXT), words=True),
    ISSUE_TEXT: Condition(_holds, (steps.STRONGER, steps.SPLIT, steps.EDIT_ISSUE, steps.RUN_NEW_TEXT), words=True),
    DISK_FULL: Condition(_disk, (steps.RAISE_DISK, steps.EDIT_ISSUE, steps.RUN_NEW_TEXT), words=True),
    NO_MODEL_KEY: Condition(_key, (steps.ADD_MODEL_KEY,)),
    NO_GITHUB: Condition(_github, (steps.RECONNECT_GITHUB,)),
    APP_MISSING: Condition(_asked, (steps.INSTALL_APP,)),
    SANDBOX_REFUSES: Condition(
        _fixed, (steps.ALLOW_IN_SANDBOX, steps.SETTING_FIXED, steps.EDIT_ISSUE, steps.RUN_NEW_TEXT), words=True
    ),
    NOT_A_MUXXY_DEV: Condition(_dev, (steps.MAKE_MUXXY_DEV,)),
    SETTING_WRONG: Condition(_fixed, (steps.OPEN_SETTING, steps.SETTING_FIXED)),
    MUXXY_FAILED: Condition(_fixed, (steps.SETTING_FIXED,)),
    MONEY_TASK: Condition(_holds, (steps.SPEND_AGAIN, steps.SPEND_MORE, steps.SPLIT)),
    MONEY_GOAL: Condition(_room, (steps.RAISE_GOAL_BUDGET, steps.OPEN_SETTING)),
    FINDINGS: Condition(_reviewed, (steps.FIX_STRONGER, steps.FIX_AGAIN, steps.MERGE_AS_IS, steps.START_OVER)),
    FIX_UNFINISHED: Condition(_reviewed, (steps.FIX_STRONGER, steps.REVIEW_AGAIN, steps.MERGE_AS_IS, steps.START_OVER)),
    # Whether a pull request conflicts is GitHub's to say. A fix that resolved it ends the stop itself (stops.standing).
    CONFLICT: Condition(_unless_answered, (steps.RESOLVE_AND_MERGE, steps.START_OVER)),
    CHECK_FAILING: Condition(_checks, (steps.RERUN_CHECK, steps.FIX_STRONGER, steps.FIX_AGAIN, steps.MERGE_AS_IS)),
    # A reopen on GitHub is no event. Muxxy's own reopen starts the task.
    PULL_CLOSED: Condition(_unless_answered, (steps.REOPEN_PULL_REQUEST, steps.START_OVER, steps.RERUN_CHECK)),
    MERGED: Condition(_over, (steps.END_MERGED,)),
    HELD: Condition(_holds, ()),
}


def state(name: str, stop: "Stop", facts: "Facts") -> str:
    """Whether the condition the stop fell in still holds."""
    return CONDITIONS[name].check(stop, facts)
