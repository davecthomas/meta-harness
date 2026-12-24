"""The table of failures: each reading of a stop, the condition it falls in, and the steps that act on it in order
(docs/specs/actions-that-fix-the-cause.md, The table).

`reading` says what a stop's whole record reads as, and `row` gives the row of that reading. What stands in the way of a
row's steps, such as a budget with no room, is `decide`'s. A new cause is a row here.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from meta_harness.stop_steps import conditions, steps
from meta_harness.supervisor import failures

if TYPE_CHECKING:
    from meta_harness.stop_steps.stops import Stop

# The readings that are no cause, permission, system or diagnosis.
TRANSIENT, UNREAD, UNKNOWN = "transient", "unread", "unknown"
# Those that several causes share, or that a cause is read as with more of the record.
NEEDS_WORK, CHECK_STOPPED, CONFLICT_UNRESOLVED = "needs_work", "check_stopped", "conflict_unresolved"

# The kinds of a stop on which a person decides about the pull request. They keep today's steps.
HELD_KINDS = (*failures.HELD_KINDS.values(), "security_refused", "unreviewed")
# The kinds of a stop after the pull request merged.
MERGED_KINDS = (
    "merge_checks_pending",
    "merge_checks_no_output",
    "merge_checks_fix_nothing",
    "merge_checks_rounds_used",
    "merge_checks_spend_used",
    "merge_checks_fix_unfinished",
)
# A stop on the fix of a change that already merged, so its task is never started over.
FIX_OF_MERGED = "merge_fix_unresolved"

# When a step of a row is offered. ALWAYS: whenever nothing else is in its way. ONCE: until it was used in the streak.
# NO_STRONGER: only when no stronger model is left to try. REVIEWED: when its review passed. LEFT: when a review left
# findings.
ALWAYS, ONCE, NO_STRONGER, REVIEWED, LEFT = "", "once", "no_stronger", "reviewed", "findings_left"

# What a row does once its condition is over, where it is no one step: the merge or a new review (decide).
TO_REVIEW = "to_review"


@dataclass(frozen=True)
class Offer:
    """One step of a row, and when it is offered."""

    step: str
    when: str = ALWAYS


@dataclass(frozen=True)
class Row:
    """One row. own: Muxxy's own steps, in order. offers: a person's, in order. fails: whether the stop is a sysadmin's
    once the offers are used. over: what goes on once the condition is over, "" when what ends it is a person's press or
    edit, which starts the task itself."""

    condition: str
    offers: tuple[Offer, ...] = ()
    own: tuple[str, ...] = ()
    fails: bool = False
    over: str = ""


def _offers(*offered: str | Offer) -> tuple[Offer, ...]:
    return tuple(each if isinstance(each, Offer) else Offer(each) for each in offered)


def _once(step: str) -> Offer:
    return Offer(step, ONCE)


_AGAIN = Row(conditions.NOTHING, _offers(_once(steps.RUN_AGAIN)), (steps.RUN_AGAIN,), fails=True)
_UNKNOWN = Row(conditions.NOTHING, _offers(_once(steps.RUN_AGAIN)), fails=True)
_OUTAGE = Row(
    conditions.SYSTEM_DOWN, _offers(_once(steps.RUN_AGAIN)), (steps.RUN_AGAIN,), fails=True, over=steps.RUN_AGAIN
)
_TOO_BIG = Row(
    conditions.TOO_BIG,
    _offers(steps.STRONGER, Offer(steps.SPLIT, NO_STRONGER), Offer(steps.EDIT_ISSUE, NO_STRONGER)),
    (steps.STRONGER, steps.SPLIT),
)
_FIX_UNFINISHED = Row(
    conditions.FIX_UNFINISHED,
    _offers(steps.FIX_STRONGER, steps.OPEN_PULL_REQUEST, Offer(steps.MERGE_AS_IS, LEFT), steps.START_OVER),
    (steps.FIX_STRONGER,),
    over=TO_REVIEW,
)
_NO_CHANGE = Row(
    conditions.ISSUE_TEXT, _offers(steps.STRONGER, Offer(steps.EDIT_ISSUE, NO_STRONGER)), (steps.STRONGER,)
)
_CHECK_STOPPED = Row(
    conditions.CHECK_FAILING,
    _offers(_once(steps.RERUN_CHECK), Offer(steps.MERGE_AS_IS, REVIEWED), steps.OPEN_PULL_REQUEST),
    (steps.RERUN_CHECK,),
    over=TO_REVIEW,
)
_NO_KEY = Row(conditions.NO_MODEL_KEY, _offers(steps.ADD_MODEL_KEY), over=steps.RUN_AGAIN)
_APP = Row(conditions.APP_MISSING, _offers(steps.INSTALL_APP), over=steps.RUN_AGAIN)
_SANDBOX = Row(
    conditions.SANDBOX_REFUSES,
    _offers(steps.EDIT_ISSUE, steps.ALLOW_IN_SANDBOX, steps.SETTING_FIXED),
    over=steps.RUN_AGAIN,
)
_SETTING = Row(conditions.SETTING_WRONG, _offers(steps.OPEN_SETTING, steps.SETTING_FIXED), over=steps.RUN_AGAIN)
_DEV = Row(conditions.NOT_A_MUXXY_DEV, _offers(steps.MAKE_MUXXY_DEV), over=steps.RUN_AGAIN)
_MONEY = Row(
    conditions.MONEY_TASK,
    _offers(_once(steps.SPEND_AGAIN), steps.SPLIT, steps.SPEND_MORE, steps.OPEN_PULL_REQUEST),
)
_FINDINGS = Row(
    conditions.FINDINGS,
    _offers(steps.FIX_STRONGER, _once(steps.FIX_AGAIN), steps.MERGE_AS_IS, steps.OPEN_PULL_REQUEST, steps.START_OVER),
    (steps.FIX_STRONGER, steps.START_OVER),
    over=TO_REVIEW,
)
_CONFLICT = Row(
    conditions.CONFLICT,
    _offers(_once(steps.RESOLVE_AND_MERGE), steps.OPEN_PULL_REQUEST, steps.START_OVER),
    (steps.RESOLVE_AND_MERGE,),
    over=TO_REVIEW,
)
_NO_VERDICT = Row(
    conditions.NOTHING, _offers(_once(steps.REVIEW_AGAIN), steps.OPEN_PULL_REQUEST), (steps.REVIEW_AGAIN,)
)
_AFTER_MERGE = Row(conditions.MERGED, own=(steps.END_MERGED,))
_HELD = Row(conditions.HELD)
# A failure nothing has read yet: no step until it is, or until it has waited too long and is unknown.
_UNREAD = Row(conditions.NOTHING)
# Where a row sends a stop once its steps are used.
MUXXY_FAILED = Row(conditions.MUXXY_FAILED, _offers(steps.SETTING_FIXED), over=steps.RUN_AGAIN)

ROWS: dict[str, Row] = {
    **dict.fromkeys(HELD_KINDS, _HELD),
    **dict.fromkeys(MERGED_KINDS, _AFTER_MERGE),
    # Causes.
    "WorkerShutdown": _AGAIN,
    "TimeoutError": _AGAIN,
    "PlannerUnavailable": _AGAIN,
    "BudgetUnavailable": _AGAIN,
    "sandbox_broke": _AGAIN,
    "SandboxUnavailable": _OUTAGE,
    "HarnessUnavailable": _OUTAGE,
    "ServiceLost": _OUTAGE,
    "harness_error": _OUTAGE,
    "server_shutdown": _OUTAGE,
    "GatewayUnavailable": _OUTAGE,
    "model_error": _OUTAGE,
    "every_candidate_failed": _OUTAGE,
    "no_attempt_finished": _OUTAGE,
    "checks_stopped_outside": Row(
        conditions.SYSTEM_DOWN,
        _offers(_once(steps.RERUN_CHECK), steps.OPEN_PULL_REQUEST),
        (steps.RERUN_CHECK,),
        over=steps.RERUN_CHECK,
    ),
    NEEDS_WORK: Row(
        conditions.CHANGE_NOT_MERGED,
        _offers(steps.EDIT_ISSUE, steps.RUN_AGAIN),
        (steps.FIND_CHANGE,),
        over=steps.RUN_AGAIN,
    ),
    "check_limit_low": Row(conditions.CHECK_LIMIT_LOW, over=steps.RERUN_CHECK),
    "check_limit_unknown": _CHECK_STOPPED,
    CHECK_STOPPED: _CHECK_STOPPED,
    "merge_refused_check_stopped": _CHECK_STOPPED,
    "max_turns": _TOO_BIG,
    "turn_limit": _TOO_BIG,
    "max_minutes": _TOO_BIG,
    "time_limit": _TOO_BIG,
    "cut_off": Row(conditions.ISSUE_TEXT, _offers(steps.STRONGER, steps.SPLIT, steps.EDIT_ISSUE)),
    "nothing_changed": _NO_CHANGE,
    "workflow_change_insecure": _NO_CHANGE,
    "DiskLimit": Row(conditions.DISK_FULL, _offers(steps.EDIT_ISSUE, steps.RAISE_DISK), over=steps.RUN_AGAIN),
    "NoModelKey": _NO_KEY,
    "GrantMissing": _APP,
    "RepoNotInstalled": _APP,
    "sandbox_blocked": _SANDBOX,
    "HarnessConfigError": _SETTING,
    "ImageMissing": _SETTING,
    "NotAMuxxyDev": _DEV,
    "spend_limit": _MONEY,
    "spend_limit_used": _MONEY,
    "fix_spend_used": _MONEY,
    "run_cleanup_failed": Row(conditions.MONEY_TASK, _offers(_once(steps.SPEND_AGAIN)), fails=True),
    "goal_budget_ended": Row(conditions.MONEY_GOAL, _offers(steps.RAISE_GOAL_BUDGET), over=steps.RUN_AGAIN),
    "fix_rounds_used": _FINDINGS,
    "fix_changed_nothing": _FINDINGS,
    "insecure_no_round": _FINDINGS,
    "checks_still_fail": Row(
        conditions.CHECK_FAILING,
        _offers(steps.FIX_STRONGER, steps.OPEN_PULL_REQUEST, _once(steps.RERUN_CHECK), steps.MERGE_AS_IS),
        (steps.FIX_STRONGER,),
        over=TO_REVIEW,
    ),
    CONFLICT_UNRESOLVED: Row(
        _CONFLICT.condition, _CONFLICT.offers, (steps.RESOLVE_AND_MERGE, steps.START_OVER), over=TO_REVIEW
    ),
    "clean_conflict_no_round": _CONFLICT,
    "pull_left_closed": Row(
        conditions.PULL_CLOSED, _offers(steps.REOPEN_PULL_REQUEST, steps.START_OVER), over=steps.RERUN_CHECK
    ),
    **dict.fromkeys(failures.REVIEWER_STOPS, _NO_VERDICT),
    "workflow_change_not_approved": Row(conditions.NOTHING, _offers(steps.ASK_AGAIN)),
    # Permissions.
    "model_key": _NO_KEY,
    "github_connection": Row(conditions.NO_GITHUB, _offers(steps.RECONNECT_GITHUB), over=steps.RUN_AGAIN),
    "github_app": _APP,
    "github_app_permission": _APP,
    "sandbox": _SANDBOX,
    # Diagnoses. `spend_limit` and `cut_off` are causes too, with the same rows.
    "grant_spend_limit": _UNKNOWN,
    "grant_refused": _SETTING,
    "config": _SETTING,
    "not_held": _DEV,
    "no_change": _NO_CHANGE,
    "limit": _TOO_BIG,
    "model": _OUTAGE,
    "infrastructure": _OUTAGE,
    "clean_conflict": _CONFLICT,
    "fix_rounds": _FINDINGS,
    "no_verdict": _NO_VERDICT,
    # The rest.
    TRANSIENT: _AGAIN,
    UNREAD: _UNREAD,
    UNKNOWN: _UNKNOWN,
}


def reading(stop: "Stop", task: dict[str, Any] | None = None, model_read: str = "") -> str:
    """What the stop's whole record reads as: a name with a row (`row`), or the id of an outside system.

    task: the stopped task's row, whose goal and repo say whether its work reaches GitHub as the App. Without it, a
    record that names no App reads as a missing connection. model_read: what the model that reads failures read this
    failure as (ledger.finding), "" when it has not.

    A record that only the model can settle is UNREAD until it has. A cause that this code does not know is no cause."""
    kind = stop.reason_kind or ""
    if kind in HELD_KINDS or kind in MERGED_KINDS:
        return kind
    # A stop of parallel attempts has the cause they share, which its kind does not say.
    record = {
        "status_reason": stop.reason,
        "reason_kind": stop.cause or stop.reason_kind,
        "reason_facts": stop.reason_facts,
        failures.MODEL_READ: model_read,
    }
    if stop.cause:
        record["reason_facts"] = {key: said for key, said in (stop.reason_facts or {}).items() if key != "cause"}
    found = failures.of(record | {name: task.get(name) for name in ("goal_id", "repo")}) if task else _read(record)
    if kind == FIX_OF_MERGED and not found.cause:
        return CHECK_STOPPED
    if found.cause:
        resolving = found.cause == "fix_changed_nothing" and (stop.reason_facts or {}).get("asked") == "conflict"
        return CONFLICT_UNRESOLVED if resolving else found.cause
    return (
        found.permission
        or (NEEDS_WORK if found.unmerged else "")
        or found.outside
        or (TRANSIENT if found.known and found.kind == failures.TRANSIENT else "")
        or found.diagnosis
        or (UNKNOWN if found.known else UNREAD)
    )


def _read(record: dict[str, Any]) -> failures.Read:
    return failures.read(
        record["status_reason"], record["reason_kind"], record["reason_facts"], record[failures.MODEL_READ]
    )


def row(read_as: str, has_pull: bool) -> Row:
    """The row of a reading, for a stop with a pull request or with none. An outside system with no row of its own is an
    outage, and a name this code does not know is unknown."""
    found = ROWS.get(read_as)
    if found is None:
        from meta_harness import outside  # not at module level: the record of a stop imports this module

        return _OUTAGE if outside.get(read_as) else _UNKNOWN
    if found is _TOO_BIG and has_pull:
        return _FIX_UNFINISHED
    if found is _NO_VERDICT and not has_pull:
        return _AGAIN
    return found


def condition_of(stop: "Stop") -> str:
    """The condition the stop fell in, by its own record alone."""
    return row(stop.reads_as or reading(stop), bool(stop.pr_url)).condition


def system_of(read_as: str) -> str:
    """The outside system the reading names, "" when it names none."""
    cause = failures.CAUSES.get(read_as)
    if cause is not None:
        return cause.system or ""
    from meta_harness import outside  # as in `row`

    return read_as if outside.get(read_as) else ""
