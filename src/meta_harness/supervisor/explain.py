"""What went wrong with a task or an issue, said for a person: what happened, why, and what to do.

A failure is recorded as one line of text (a task's status_reason, an issue's refused_reason). The console
once read that line with its own patterns and decided from it what had failed and which way out to offer, so
two pages could say two things about one failure. This module reads it once, on the server, and the Task API
serves the answer with the task's standing (`moves.served`), the goal's issues with each issue: the console
draws it and decides nothing.

A diagnosis is {kind, summary, cause, fix, detail, remedies}. kind is shared by failures of the same kind, so a
list can say them once. remedies are the links and the retry a message about several tasks offers: `retry`,
`retry_more` (a retry with a higher spend limit, since the last was used up), `task`, `config` and `issue`.
One task's own buttons are its standing's moves, which follow its goal's autonomy; these never stand in for them.
"""

import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from meta_harness import budget_request, display

if TYPE_CHECKING:
    from meta_harness.supervisor.failures import Read

Diagnosis = dict[str, Any]


def _unwrap(reason: str) -> str:
    """The error that matters, without the wrappers the workflow and Temporal put around it."""
    text = reason.strip()
    text = re.sub(r"^TaskFailed:\s*", "", text)
    text = re.sub(r"^run \d+ on \S+ ended for good:\s*", "", text)
    text = re.sub(r"^run_harness failed \((\w+)\):\s*(?:\1:\s*)?", "", text)
    return text


def _said(summary: str, cause: str, fix: str, remedies: list[str]) -> Diagnosis:
    return {"summary": summary, "cause": cause, "fix": fix, "remedies": remedies}


CLEAN_CONFLICT = _said(
    "The review passed, but the pull request conflicts with the branch it merges into",
    "Resolving the conflict takes a fix round, and the task had used all of its fix rounds. The review itself passed.",
    "Press Merge. Muxxy resolves any conflict first, and the pull request merges once its checks and review pass.",
    ["task", "retry"],
)
# The same, for a review that passed at the pull request's head while nothing kept it from merging but its loop
# stopping (supervisor/rules.py _parked, said.py review_clean_unmerged): it does not conflict.
CLEAN_UNMERGED = _said(
    "The review passed, and the pull request has not merged",
    "The review passed at the pull request's current commit, and its review loop ended before the merge.",
    "Press Merge. The pull request merges once its checks pass.",
    ["task", "retry"],
)
# A running task held for budget, for its own spend limit or for its goal's budget (budget_request.held_for).
BUDGET_HOLD = {
    "kind": "budget_hold",
    **_said(
        "Paused: the task reached its spend limit",
        "Muxxy keeps the work so far, and the run goes on as soon as the task has more to spend.",
        "Open the task and raise its spend limit to carry on, or end it there.",
        ["task"],
    ),
}
BUDGET_HOLD_GOAL = {
    "kind": "budget_hold_goal",
    **_said(
        "Paused: the goal has too little budget left",
        "Muxxy keeps the work so far, and the run goes on as soon as the goal has more to spend.",
        "Open the task and raise the goal's budget to carry on, or end it there.",
        ["task"],
    ),
}


class _Found:
    """What a failure's words carried (failures.Read): its groups, read as a match's are (found[1] is the first),
    and what a second model found missing after a run changed nothing."""

    def __init__(self, groups: tuple[str | None, ...] = (), missing: str = ""):
        self.groups, self.missing = groups, missing

    def __getitem__(self, index: int) -> str:
        return str(self.groups[index - 1] or "") if 0 < index <= len(self.groups) else ""


def _card(
    kind: str, remedies: list[str], facts: Callable[["_Found", str], dict[str, str]] | None = None
) -> Callable[["_Found", str], Diagnosis]:
    """The card of a diagnosis: said.py's one entry for it (STOPS), its longer account filled with the facts its words
    carried. The needs list, the tracker and the run's status say the same `what` and `next` (said.stop)."""

    def write(found: "_Found", detail: str) -> Diagnosis:
        from meta_harness import said

        entry, named = said.STOPS[kind], (facts(found, detail) if facts else {})
        return {
            "summary": entry.what.rstrip("."),
            "cause": said.fill(entry.more, named),
            "fix": entry.next,
            "remedies": remedies,
            "facts": named,
        }

    return write


def _checked(found: "_Found", _detail: str) -> dict[str, str]:
    """What a second model found of a run that changed nothing: the work missing, or no check made."""
    if found.missing:
        return {
            "checked": "A second model then read the branch the task works from and found the work missing: "
            f"{found.missing}"
        }
    return {"checked": "No second model checked whether the work is already done."}


# Each diagnosis, in the order failures.DIAGNOSES checks their words: (kind, its card). A card's words are said.py's
# (STOPS); here are only the facts it reads from what the words carried (failures.Read.found) and the remedies it offers.
RULES: list[tuple[str, Callable[["_Found", str], Diagnosis]]] = [
    ("grant_spend_limit", _card("grant_spend_limit", ["retry"], lambda m, _: {"usd": display.money(m[1])})),
    ("grant_refused", _card("grant_refused", ["retry", "config"], lambda m, _: {"status": m[1]})),
    ("config", _card("config", ["config", "retry"])),
    ("not_held", _card("not_held", ["retry", "task"])),
    ("spend_limit", _card("spend_limit", ["retry_more", "task"], lambda m, _: {"limit": m[1] or "spend limit"})),
    ("cut_off", _card("cut_off", ["retry", "task", "issue"])),
    ("no_change", _card("no_change", ["issue", "task", "retry"], _checked)),
    ("limit", _card("limit", ["retry", "config"])),
    ("model", _card("model", ["retry", "task"])),
    ("infrastructure", _card("infrastructure", ["retry", "task"])),
    # The review passed, and the merge found the pull request conflicting with its base, with no fix round left
    # to resolve it: what is left is the conflict, not the review (failures.clean_blocked).
    ("clean_conflict", lambda _m, _d: CLEAN_CONFLICT),
    ("fix_rounds", _card("fix_rounds", ["task", "retry"], lambda m, _: {"rounds": m[1] or "its"})),
    ("no_verdict", _card("no_verdict", ["retry", "task"])),
]

# The failures that end a task: what a diagnosis is about, besides a budget hold.
FAILED = ("failed", "review_unresolved")


# The diagnoses whose words need nothing from the reason: a recorded cause that names one gets it whatever the
# reason says. A spend limit's names its amount when the reason has it.
WORDLESS = (
    "config",
    "not_held",
    "cut_off",
    "no_change",
    "limit",
    "model",
    "infrastructure",
    "clean_conflict",
    "no_verdict",
    "spend_limit",
)


def of_reason(
    reason: str | None,
    unresolved: bool = False,
    kind: str | None = None,
    facts: dict[str, Any] | None = None,
    model_read: str = "",
) -> Diagnosis:
    """What a recorded failure says. kind and facts: what was recorded beside the line. When they name a cause
    (failures.CAUSES), the card is that cause's: the diagnosis it names, else its own sentence and the move that lifts it
    (`_unmatched`). The line's words choose a diagnosis only for a record with no cause the table knows: the first rule
    they match, else the record's own sentence. A record's words once chose one for a cause that names none, so a
    sandbox that refused a host was said as a system that stopped answering while a person was asked to allow it.
    unresolved: the line ended a review loop, not a run. model_read: what the model that reads failures read the record
    as (failures.MODEL_READ), which settles a cause its record alone cannot (failures.UNSETTLED)."""
    from meta_harness.supervisor import failures

    recorded = reason or ""
    detail = _unwrap(recorded)
    words = failures.from_words(recorded)
    read = failures.read(recorded, kind, facts, model_read)
    diagnosis = read.diagnosis
    found = _Found(words.found, words.missing)
    if read.cause in failures.CHECK_CAUSES:
        return {"kind": read.cause, "detail": detail, **_check_stop(read, facts)}
    if read.cause == failures.CHECKS_STILL_FAIL:
        return {"kind": read.cause, "detail": detail, **_still_fail(facts)}
    if read.permission:
        # What only a person gives: said in the words of the situation the Task Manager asks about it in
        # (failures.PERMISSION_SITUATIONS), so the card, the tracker, the run's status and the task's page agree.
        return _permission(read, detail, kind, facts)
    writers = dict(RULES)
    if diagnosis in writers and (words.diagnosis == diagnosis or diagnosis in WORDLESS):
        return {"kind": diagnosis, "detail": detail, **writers[diagnosis](found, detail)}
    if not failures.cause_of(kind, facts) and words.diagnosis in writers:
        return {"kind": words.diagnosis, "detail": detail, **writers[words.diagnosis](found, detail)}
    return _unmatched(detail, unresolved, read, kind, facts)


# The summary of a review loop that ended on a pull request's check that stopped, where no failure was the work's
# (failures.of_check), by its cause. No review has findings, so none of these speaks of one.
CHECK_SUMMARIES = {
    "checks_stopped_outside": "A check did not pass while GitHub Actions was having trouble",
    "check_limit_low": "A check's time limit is too low",
    "check_limit_unknown": "A check stopped at its time limit",
    "check_stopped": "A check stopped before it finished",
}


def _check_stop(read: "Read", facts: dict[str, Any] | None) -> dict[str, Any]:
    """What a check that stopped says on the task's card: what happened, in its cause's sentence with the check's
    recorded data named, and what lets it go on: wait for GitHub Actions, wait for the repo's time limit
    (supervisor/rules.py _limit_low), or retry, which starts the check again. Every card offers Retry, though nobody
    is asked about the task: a person who raised a limit by hand or updated the branch sends the task through its
    checks with it."""
    from meta_harness import said
    from meta_harness.supervisor import failures

    cause = read.cause
    fix = _lifted(read) if read.lift == failures.WAIT and read.outside else said.KINDS[cause].next
    return _said(CHECK_SUMMARIES[cause], said.happened(cause, facts), fix, ["task", "retry"])


def _still_fail(facts: dict[str, Any] | None) -> dict[str, Any]:
    """What checks that still fail after a fix round that changed nothing say on the task's card
    (failures.CHECKS_STILL_FAIL): the round and the checks, in the cause's sentence, and what a person does. No review
    found anything, so nothing here speaks of findings. The fix run's answer, which usually says why the check fails
    outside the change, is in the pull request's description, where the task's page shows each fix round's."""
    from meta_harness import said
    from meta_harness.supervisor import failures

    return _said(
        "A fix round changed nothing, and the checks it was asked to fix still fail",
        said.happened(failures.CHECKS_STILL_FAIL, facts),
        said.RETRY_OR_MERGE,
        ["task", "retry"],
    )


# What to do about a failure no rule writes when a new run can pass now (failures.RUN).
RETRY = "Retry the task."
# What to do when only a person's step lifts the cause, and neither said.py STOPS has a sentence for its diagnosis nor
# said.py KINDS one for the cause.
PERSONS_STEP = "Fix what stopped it, then retry the task."


def _unmatched(
    detail: str, unresolved: bool, read: "Read", kind: str | None, facts: dict[str, Any] | None
) -> Diagnosis:
    """A failure no rule writes. Its cause is the sentence said.py has for the record's kind, else the line as
    recorded, in the words a person reads (said.inline): the needs list, the tracker and the Task Manager say this
    cause too (said.stop), so it holds no internals. Its fix is the move that lifts the cause
    (failures.Read.lift), which a failed task's moves offer first (moves.ranked), so the card and the buttons
    agree. A review loop that stopped with a review's findings standing (failures.findings_left) has the review's
    own fix; one that stopped on any other cause has its cause's. Its kind is the cause the table knows for it, the
    one it settled as when it is unsettled (failures.settled), else the line."""
    from meta_harness import said
    from meta_harness.supervisor import failures

    if kind and kind in said.KINDS:
        cause = said.happened(kind, facts)
    else:
        line = said.inline(detail)
        cause = f"Muxxy recorded: {line}" if line else "No reason was recorded."
    findings = unresolved and failures.findings_left(read.cause)
    if findings:
        fix = "Read the last review on the task's page, then merge, retry or fix it yourself."
    else:
        fix = _lifted(read)
    issue = not findings and read.lift == "edit_issue"
    return {
        "kind": read.cause or failures.cause_of(kind, facts) or f"other:{detail}",
        "summary": "The review loop ended without a clean review" if unresolved else "The task failed",
        "cause": cause,
        "fix": fix,
        "remedies": ["issue", "task", "retry"] if issue else ["task", "retry"],
        "detail": detail,
    }


def _permission(read: "Read", detail: str, kind: str | None, facts: dict[str, Any] | None) -> Diagnosis:
    """A failure that lacks what only a person gives, in the one entry said.py has for the situation the Task
    Manager asks about it in. Its kind is the cause the record names, else that situation."""
    from meta_harness import said
    from meta_harness.supervisor import failures

    permission = str(read.permission)
    situation = failures.PERMISSION_SITUATIONS[permission]
    named = {"what": (facts or {}).get("what") or "", "needs": (facts or {}).get("needs") or ""}
    return {
        "kind": read.cause or failures.cause_of(kind, facts) or situation,
        "summary": "The task failed",
        "cause": said.happened(situation, named),
        "fix": said.next_of(situation, named),
        "remedies": ["issue", "task", "retry"] if permission == "sandbox" else ["task", "retry"],
        "detail": detail,
    }


def _lifted(read: "Read") -> str:
    """What to do about a failed task, or a review loop that stopped on a cause that left no review's findings, from what
    lifts its cause (failures.Read.lift): retry it now; retry it once the outside system it waits for answers; nothing,
    while Muxxy waits for a change the task needs to merge; take the person's step the move names, then retry; or, for a
    step no button does, the step said.py STOPS gives for its diagnosis."""
    from meta_harness import outside, said
    from meta_harness.supervisor import failures, moves

    if read.lift == failures.WAIT and read.unmerged:
        # The Task Manager's own words for that wait (rules.py waits_for_work), so the card and the standing agree.
        return said.KINDS["waits_for_work"].next
    if read.lift == failures.WAIT:
        system = outside.get(read.outside)
        if system is None:
            return RETRY
        called = re.sub(r"^The ", "the ", system.called)
        return f"Retry the task once {called} answers again."
    if read.lift == failures.PERSON:
        if read.diagnosis and read.diagnosis in said.STOPS:
            return said.STOPS[read.diagnosis].next
        # A cause with a sentence of its own says the person's step, such as raising the goal's budget.
        return said.KINDS[read.cause].next if read.cause in said.KINDS else PERSONS_STEP
    if read.lift != failures.RUN and read.lift in moves.MOVES:
        return f"{moves.MOVES[read.lift]} Then retry the task."
    return RETRY


def named(reason: str | None) -> str | None:
    """The summary of a recorded failure line when a rule knows it, else None: for one run's line among many."""
    found = of_reason(reason)
    return None if str(found["kind"]).startswith("other:") else str(found["summary"])


def refused(reason: str) -> Diagnosis:
    """Why the planner made no task for an issue, and what to do about it."""
    from meta_harness.supervisor import failures

    no_checks = failures.from_words(reason).no_checks
    if no_checks:
        return {
            "kind": "refused_no_checks",
            **_said(
                "Not started: the issue names no acceptance checks",
                "A task needs commands that prove its work. The issue lists none, and the repo has no default checks "
                "in Configuration.",
                'Add an "## Acceptance checks" section to the issue with one command per line, or give the repo '
                "default checks in Configuration. Muxxy reads the issue again the next time it checks the goal's "
                "issues, and makes a task for it.",
                ["issue", "config"],
            ),
            "detail": reason,
        }
    return {
        "kind": "refused",
        **_said(
            "Not started: the Goal Planner refused the issue",
            f"The Goal Planner did not make a task for it: {reason}.",
            "Edit the issue to fix that. Muxxy reads it again the next time it checks the goal's issues.",
            ["issue"],
        ),
        "detail": reason,
    }


def diagnose(task: dict, situation: str = "", conflict: bool = True, standing: dict | None = None) -> Diagnosis | None:
    """What went wrong with the task, or None when nothing did: a task that failed or ended its review
    unresolved, or a running task held for budget. situation: the supervisor's, whose finding that the review
    passed (review_clean_conflict) is said as that, and whose wait for a change that went stale
    (waits_for_work_stale) gives the person's step. conflict: for a review that passed, whether the Task Manager
    found the pull request conflicting with its base (failures.review_conflicts); a card speaks of a conflict only
    then. standing: the task's, as standing.for_tasks serves it; the task's own by default. For a task that needs
    another change first it says what ends the wait, so the card gives that step and no other."""
    status = str(task.get("status") or "")
    reason = task.get("status_reason")
    if status == "running" and task.get("waiting_on") == "budget":
        # Only the one budget that lifts the hold, as the supervisor's decision names it.
        held = BUDGET_HOLD_GOAL if budget_request.held_for(reason) == "goal" else BUDGET_HOLD
        return {**held, "detail": reason or ""}
    if status not in FAILED:
        return None
    from meta_harness.supervisor import failures

    found = of_reason(
        reason,
        unresolved=status == "review_unresolved",
        kind=task.get("reason_kind"),
        facts=task.get("reason_facts"),
        model_read=str(task.get(failures.MODEL_READ) or ""),
    )
    if situation == "review_clean_conflict":
        clean = {**found, "kind": "clean_conflict", **(CLEAN_CONFLICT if conflict else CLEAN_UNMERGED)}
        if found["kind"] != "clean_conflict" and not failures.left_findings(task):
            # Its loop stopped after the review passed on a cause of its own, such as a spend limit or an outage: the
            # card says that cause where the used fix rounds would be, and still asks for the merge.
            from meta_harness import said

            clean["cause"] = f"{said.stop(found)[0]} The review itself passed."
        return clean
    if failures.of(task).unmerged:
        from meta_harness import said
        from meta_harness.supervisor import moves

        # The Task Manager says what the wait ends with: an issue's close, the default branch, or a person's step.
        held = standing or task.get("standing") or {}
        step = str(held.get("next") or "") if held and not moves.behind(held, task) else ""
        if not step and situation == "waits_for_work_stale":
            step = said.KINDS[situation].next
        return {**found, "fix": step} if step else found
    return found


def stop_title(task: dict) -> str | None:
    """What titles the step a review_unresolved task stopped at, when its loop stopped on a cause that left no
    review's findings (failures.left_findings): its card's summary, such as "A check stopped at its time limit". None
    for any other task, and for one whose review left findings, which its status titles. The task's status event
    carries it (tasks/service.py), so every page titles that step in the same words, for a stop long past too."""
    from meta_harness.supervisor import failures

    if task.get("status") != "review_unresolved" or failures.left_findings(task):
        return None
    found = diagnose(task)
    return str(found["summary"]) if found else None


def for_issue(link: dict, task: dict | None) -> Diagnosis | None:
    """What went wrong with a goal's issue: the planner's refusal when it made no task, else its task's."""
    if link.get("refused_reason"):
        return refused(str(link["refused_reason"]))
    if task:
        held = task.get("standing") or {}
        return diagnose(task, str(held.get("situation") or ""), bool(held.get("review_conflicts")))
    return None
