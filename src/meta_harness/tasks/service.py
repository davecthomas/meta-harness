"""The task service and its Task API.

    POST /v1/tasks                       submit a task, idempotent on the caller's external_ref
    GET  /v1/tasks?external_ref=...      the caller's task with that external_ref
    GET  /v1/tasks?status=queued,...     list tasks; a caller sees its own, a service sees all
    GET  /v1/tasks/{id}                  the task; `held` says why the scheduler holds a queued one
    POST /v1/tasks/{id}/cancel           cancel a task that has not started, or flag a running one
    POST /v1/tasks/{id}/review/claim, /release, /verdict   an operator takes a review over, gives it back, or
                                         gives their verdict
    POST /v1/tasks/{id}/status           a control-plane service moves a task (service keys only)
    GET  /v1/tasks/health-impact         current blocks or the state of named tasks (service keys only)
    POST /v1/tasks/{id}/pull_stands      the planner says where a parked task's pull request is (service keys only)
    POST /v1/tasks/{id}/pressed          note a step a person pressed on a stopped task, which starts it later
    POST /v1/tasks/{id}/splitting        the planner starts or ends a split of the task's issue (service keys only)
    POST /v1/stops/fixed                 a sysadmin says an error is fixed, for every task it stopped
    GET  /health

Callers authenticate with a Task API key (MH_TASK_API_KEYS). Control-plane
services use a service key (MH_SERVICE_KEYS), which may also create review and
fix tasks and set any task's status. Each change appends an event.
"""

from meta_harness import errors
import json
import logging

from collections.abc import Callable
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Literal
from datetime import date, datetime, timedelta, timezone

import psycopg
from fastapi import Depends, FastAPI, Query, Response
from pydantic import BaseModel, Field

from meta_harness import inbound
from meta_harness import clients, passes, said, shown, sorting, spoken
from meta_harness import access_levels, auth, budget_request, db, display, local_repos, owners, prompts
from meta_harness import code_hosts
from meta_harness.planner import trust
from meta_harness.scheduler import holds
from meta_harness.supervisor import explain, failures, ledger, moves, pulls, rules, standing
from meta_harness.stop_steps import checked, noted, steps, stops
from meta_harness.stop_steps.checked import Seen
from meta_harness.supervisor.goals import GoalEnd
from meta_harness.tasks import (
    approval_api,
    health_impact as impact,
    kinds,
    leaderboard,
    performance,
    questions,
    refreshing,
    reviewers,
    reviews,
    run_times,
    spend,
    steering,
    store,
    workflow_changes,
)
from meta_harness.events import following, pages
from meta_harness.events.client import Events
from meta_harness.work import Work


Caller = inbound.Caller


class SeenIn(BaseModel):
    """The task as a service read it before it acts on it (stop_steps/checked.py Seen)."""

    status: str
    status_changed_at: datetime
    retries: int = Field(ge=0)
    pr_url: str | None = Field(default=None, max_length=500)
    reason_kind: str | None = None
    status_reason: str | None = None


def _seen(given: SeenIn | None) -> Seen | None:
    return Seen.of(given.model_dump()) if given is not None else None


class TaskIn(BaseModel):
    external_ref: str = Field(min_length=1, max_length=300)
    repo: str = Field(min_length=1)
    task_type: str
    priority: int = 0
    title: str = Field(min_length=1, max_length=300)
    description: str
    acceptance_checks: list[str]
    parent_task_id: str | None = None
    goal_id: str | None = None
    depends_on: list[str] | None = None
    paths: list[str] | None = None
    complexity: str | None = None
    max_tier: str | None = None
    max_usd: Decimal | None = Field(default=None, gt=0)
    pin: str | None = None
    # The repos its runs read besides their own, cloned read-only at /repos/<owner>/<name>.
    reads: list[str] = Field(default_factory=list)
    # What the task is for beside its type (tasks/kinds.py), set once when it is made: "" for an ordinary task, and for
    # a request that names none.
    kind: str = ""
    # For the fix of a document that becomes a new file: the text its pull request's first commit adds at its path.
    seed: str | None = None
    # For the review and fix, or the review alone, of a pull request Muxxy did not open (kinds.ADOPTED): that pull
    # request's URL, the task's from the moment it is made. Only a control-plane service sends one, with such a kind.
    pr_url: str | None = Field(default=None, min_length=1, max_length=300)
    # The hash of its issue's title and body as the tracker returned them (planner/copies.py issue_words), from the
    # planner, which sends it whenever it sends the text.
    words: str | None = Field(default=None, max_length=64)
    # Why a control-plane service submits an issue that has a task already, which starts that task again when it ended.
    # retake: Muxxy takes up a canceled one of its goal, which is a start like any other (stop_steps/checked.py). The
    # rest have a reason of their own: a plan or a document's review made it, another goal took the issue in, or a person
    # added the issue back or undid its split. Left out by a service from before it, as during a deploy: as the rest.
    renews: Literal["retake", "plan", "other_goal", "taken_back", "undo_split"] | None = None
    # For a retake: the canceled task its sender decided on, so one that started again since is refused. Left out by a
    # service from before it, which has the task as it is taken.
    seen: SeenIn | None = None

    def new(self) -> store.NewTask:
        """The task to make, or to make one over from."""
        return store.NewTask(**self.model_dump(exclude={"renews", "seen"}))


# A task left with its pull request open and no workflow watching it; an operator clears it.
# A comma list of stages (shown.STAGES), for the list's stage filter.
STAGE_LIST = rf"^({'|'.join(shown.STAGES)})(,({'|'.join(shown.STAGES)}))*$"
CLEARABLE = ("ready", "review_unresolved")
# A move to one of these is logged, failed as an error and the rest as warnings, whoever set it.
LOGGED_STATUSES = ("failed", "review_unresolved", "canceled")

# The words to a running task that carry no text for its run (MessageIn.when).
WORDLESS = ("stop", "pause", "resume", "choose")

log = logging.getLogger("meta_harness.tasks")


class AttemptsIn(BaseModel):
    count: int = Field(ge=1, le=4)


class MessageIn(BaseModel):
    text: str = Field(default="", max_length=8000)
    # next_turn: steer the agent at its next turn. after_stop: when it would otherwise stop. stop: end the run
    # after the turn in progress, keeping its work.
    when: str = "next_turn"


class CancelIn(BaseModel):
    reason: str = "canceled through the Task API"
    # How its goal ended, when that is why the task is canceled: nobody decided about this task itself.
    goal_ended: GoalEnd = ""
    # What cancels it, as one of Muxxy's services knows it. Left out: its goal when goal_ended says so, else Muxxy. A
    # request a person makes themselves is always the person's, whatever it says here.
    ended_by: stops.EndedBy | None = None


class StatusIn(BaseModel):
    status: str
    reason: str | None = None
    pr_url: str | None = None
    head_sha: str | None = None
    owner: str | None = None
    # What the running task waits on an operator for: "budget", or "" once it no longer waits.
    waiting_on: str | None = None
    # The kind of change and its facts (said.py KINDS), which say what a person reads.
    reason_kind: str | None = Field(default=None, max_length=64)
    reason_facts: dict | None = None
    # The status the move is for: a task that has left it since is not moved (store.StatusChanged).
    only_from: str | None = None
    # The task as its sender read it: one that moved since is not moved (store.StatusChanged).
    seen: SeenIn | None = None
    health_impact: impact.ImpactIn | None = None
    # The open issues a task that goes to blocked waits for.
    waits_on: list[str] | None = Field(default=None, max_length=200)
    # What canceled it, for a move to canceled by a service that knows.
    ended_by: stops.EndedBy | None = None
    # Where its pull request stands, for its stop: the head, and the last commit that changed the work, which one that
    # only brings the base in does not. Sent together.
    pull_head: str | None = Field(default=None, min_length=1, max_length=64)
    work_sha: str | None = Field(default=None, min_length=1, max_length=64)


class NameIn(BaseModel):
    name: str = Field(max_length=200)


class WaitsOnIn(BaseModel):
    # None: the task waits on no issue. Empty: every issue it waited for closed.
    refs: list[str] | None = Field(max_length=200)


class TextIn(BaseModel):
    """What a task's issue says now, as the planner builds the task's text from it (planner/issue_task.py)."""

    title: str = Field(min_length=1, max_length=300)
    description: str
    acceptance_checks: list[str]
    paths: list[str] | None = None
    # Every issue the task waits for, whether or not it has closed.
    depends_on: list[str] = Field(max_length=200)
    words: str = Field(min_length=1, max_length=64)
    # Whether the words are Muxxy's own edit of the issue (planner/own_edits.py).
    own: bool = False
    # The task as the planner read it.
    seen: SeenIn


class PullStandsIn(BaseModel):
    # The pull request it is about, its head, and its last commit that changed the work.
    pr_url: str = Field(min_length=1, max_length=500)
    pull_head: str = Field(min_length=1, max_length=64)
    work_sha: str = Field(min_length=1, max_length=64)


class PressedIn(BaseModel):
    # The step the person pressed: one of stops.NOTED.
    step: str = Field(min_length=1, max_length=64)


class SplittingIn(BaseModel):
    # start: a split of the task's issue begins. end: it has ended.
    action: Literal["start", "end"]
    # For end: the attempt that began it, as its start answered.
    splitting_id: str | None = Field(default=None, min_length=1, max_length=64)


class FixedIn(BaseModel):
    # The error that is fixed, as each stop it caused names it (stops.error_key).
    error_key: str = Field(min_length=1, max_length=600)


class FindingIn(BaseModel):
    body: str = Field(min_length=1, max_length=4000)
    path: str | None = Field(default=None, max_length=500)
    line: int | None = Field(default=None, ge=1)


class VerdictIn(BaseModel):
    verdict: Literal["clean", "changes"]
    # The agent's findings the operator keeps, numbered from 1.
    keep: list[int] = Field(default_factory=list, max_length=200)
    findings: list[FindingIn] = Field(default_factory=list, max_length=100)


class RetryIn(BaseModel):
    # The task's new spend limit, for the runs of its next workflow. Left out: the limit it has.
    max_usd: Decimal | None = Field(default=None, gt=0)
    # high: the task's next runs route at least to the complex tier, a stronger model, as the supervisor's
    # retry_stronger and fix_again remedies do. Left out: the tier its runs had.
    complexity: Literal["high"] | None = None


class RecoverIn(BaseModel):
    # What the supervisor found: the task's workflow ended without ending it, or it has none.
    why: str = Field(min_length=1, max_length=500)
    # What the task's runs have spent so far, which its next workflow counts against its spend limit.
    spent_usd: Decimal = Field(default=Decimal(0), ge=0)


class ApproveIn(BaseModel):
    # The change that was shown: an approval is for that one and no other.
    digest: str = Field(min_length=64, max_length=64)


class StoppedIn(BaseModel):
    # The try of the task the kill switch stopped: a later one is not marked.
    retries: int = Field(ge=0)


class DriveIn(BaseModel):
    # merge: ask for the pull request's merge. review: send it back through checks, review and fixes.
    # restart: close the pull request and run the task fresh from the current base.
    action: Literal["merge", "review", "retry", "restart"]
    # What the supervisor found, which the task's reason carries.
    why: str = Field(min_length=1, max_length=500)
    spent_usd: Decimal = Field(default=Decimal(0), ge=0)
    # False: not one of the task's three tries, as for a retry after the worker's own restart or after an outside
    # system came back.
    counted: bool = True
    # high: the task's next runs route at least to the complex tier, for a remedy that tries a stronger model.
    complexity: Literal["high"] | None = None
    # True: a retry after the worker's own restart, which counts against the task's restart retries. False: any
    # other drive. Left out by a supervisor from before it, as during a deploy: every uncounted retry counts there.
    after_restart: bool | None = None
    # The task as the supervisor read it when it decided. Left out by one from before it, as during a deploy: the task as
    # it is when the request arrives.
    seen: SeenIn | None = None


class DismissIn(BaseModel):
    # Why the finding is wrong, or not worth a fix run: shown on the review and posted on the pull request.
    reason: str = Field(min_length=1, max_length=2000)


class BudgetIn(BaseModel):
    # raise: carry on, with max_usd as the task's new spend limit when given. end: end the task as it would have.
    action: Literal["raise", "end"]
    max_usd: Decimal | None = Field(default=None, gt=0)


def requested(task: dict) -> dict | None:
    """What a task held for budget asks for, as numbers (budget_request.parse); None for any other task."""
    if task.get("status") != "running" or task.get("waiting_on") != "budget":
        return None
    request = budget_request.parse(task.get("status_reason"))
    if request and request.get("for") == "task" and task.get("max_usd") is not None:
        # The hold's sentence counts from what the task had left when its workflow started. The limit to
        # raise is the task's whole one, which is more by what its earlier runs spent: a raise worked out
        # from the sentence alone came out below the limit the task already had, and was refused.
        from meta_harness.config import store as config_store

        limit = Decimal(str(task["max_usd"]))
        to = limit + Decimal(request["add_usd"])
        ceiling = config_store.task_spend_ceiling()
        request |= {
            "limit_usd": f"{limit:.2f}",
            "to_usd": f"{to:.2f}",
            "ceiling_usd": f"{ceiling:.2f}",
            "over_ceiling": to > ceiling,
        }
        if manager := _manager_raise(task):
            request["manager"] = manager
    return request


def _page_read[T](task: dict, unread: str, read: Callable[[], T], otherwise: T) -> T:
    """What `read` gives for the task's own page, such as whether the Task Manager is about to act on the task.
    That helps a person decide and is not the task itself, so a read that fails never takes the page down: the
    page gets `otherwise` and shows the task and its buttons as before (first principle 10). The failure is logged
    as a warning, with `unread` as its words and the task's id as their one value, for System health."""
    try:
        return read()
    except Exception:  # noqa: BLE001 - the page shows the task without this part
        log.warning(unread, task.get("id"), exc_info=True, extra={"problem": "defect"})
        return otherwise


def _goal_of(task: dict) -> dict | None:
    """The task's goal as stored, for what its page says the Task Manager will do; None for a task with no goal.

    Raises:
        goal_store.NotFound: The task names a goal that is not there.
    """
    from meta_harness.planner import store as goal_store

    if not task.get("goal_id"):
        return None
    with db.session(autocommit=True) as conn:
        return goal_store.get(conn, task["goal_id"])


def _fix_left(task: dict) -> bool:
    """Whether the task is the fix of its goal's document (kinds.DOCUMENT_FIX) that Muxxy no longer runs: not the task
    of the goal's newest fix, or that fix landed or was left. Its goal runs every fix task while it reviews its
    document (scheduler/admission.py), so a person's Retry of this one answers with Improve again, which runs the
    goal's newest fix from its findings (planner/document_improve.py). The task of a fix under way, or of one that
    ended without landing, runs again as before."""
    from meta_harness.planner import document_fix

    if kinds.of(task) != kinds.DOCUMENT_FIX or not task.get("goal_id"):
        return False
    fix = document_fix.newest(str(task["goal_id"]))
    return fix is None or fix.task_id != task["id"] or fix.state not in (document_fix.RUNNING, document_fix.ENDED)


def retry_coming(task: dict, standing: dict | None, now: datetime | None = None) -> dict:
    """Whether the Task Manager is about to retry the failed task (rules.retry_coming), and the line to show. It is
    read only where the Task Manager's record (`standing`, as stored) may claim a retry (moves.may_claim_retry).
    Nothing is coming when what the rule needs cannot be read: the page then shows Retry."""
    off = {"coming": False, "says": "", "until": None, "reason": ""}
    if not moves.may_claim_retry(standing, task):
        return off
    return _page_read(
        task,
        "task %s: whether the Task Manager retries it could not be read",
        lambda: _retry_coming(task, now or datetime.now(timezone.utc)),
        off,
    )


def with_reading(task: dict) -> dict:
    """The task with what the model that reads failures read its failure as, when the rules cannot read it alone and
    the model has (ledger.reading, failures.MODEL_READ). Every list and read of a task serves it, so its moves, its
    card, the retry the Task Manager claims and the needs list read its failure as the Task Manager does
    (failures.of). A read that fails leaves the failure unread, as the Task Manager reads it again."""
    found = _page_read(
        task, "task %s: Muxxy could not look up how a model read its failure", lambda: ledger.reading(task), ""
    )
    if found:
        task[failures.MODEL_READ] = found
    return task


def with_claims(task: dict, record: dict | None) -> dict:
    """The task with what the Task Manager says it is about to do for it: raise its limit (`budget_request`) or
    retry it (`retry`), the second as the model's reading of its failure decides (with_reading). Once such a step is
    2 minutes late, the task's standing reads these and gives the step to a person (moves.claim_passed). record: the
    Task Manager's record of the task, as stored."""
    with_reading(task)
    task["budget_request"] = requested(task)
    task["retry"] = retry_coming(task, record)
    return task


def stands(task: dict, record: dict | None, autonomy: str | None) -> dict | None:
    """The task's standing with the moves a person who may change it is offered, as its page and `mh stop-steps` read
    them. It puts on the task what they rest on. record: the Task Manager's record of the task. autonomy: its goal's."""
    _at_level(task, autonomy)
    # What the Task Manager says it is about to do comes first. Once such a step is 2 minutes late, the moves read these
    # same answers and give the step back to the person (moves.claim_passed).
    with_claims(task, record)
    return moves.served(record, task, autonomy)


def claims_passed(conn: psycopg.Connection) -> list[str]:
    """The tasks a person has though the Task Manager's record names another owner: a raise or a retry it claimed
    ran out untaken (moves.has_it). The lists by who has a task filter on the record, so they read these too, and a
    list says who has a task as the task's own page does."""
    found = store.claimable(conn)
    records = standing.for_tasks(conn, [task["id"] for task in found])
    return [
        task["id"]
        for task in found
        if (record := records.get(task["id"])) is not None
        and moves.has_it(record, with_claims(task, record)) != record.get("owner")
    ]


def _retry_coming(task: dict, now: datetime) -> dict:
    """retry_coming's answer from the reads the rule needs: the task's goal and the task policy."""
    from meta_harness.config import store as config_store
    from meta_harness.planner import store as goal_store
    from meta_harness.supervisor import rules
    from meta_harness.supervisor.remedies.drive import Retry

    # A reason the rules cannot read was read once by a model, which the task carries (with_reading): an unread one
    # reads as the work's own, so no retry is coming.
    failure = failures.of(task).kind
    try:
        goal = _goal_of(task)
    except goal_store.NotFound:
        goal = None
    status, autonomy = (goal["status"], str(goal.get("autonomy") or "standard")) if goal else ("none", "standard")
    enabled = Retry().enabled(config_store.current_document("task_policy"))
    return rules.retry_coming(task, now, enabled=enabled, failure=failure, goal=status, autonomy=autonomy)


def _at_level(task: dict, autonomy: str | None) -> None:
    """The task's own status sentence as its goal's level asks: one sentence at Assertive and YOLO, whose owner
    asked not to be asked, with the full ones under Details (said.served)."""
    if autonomy in said.BRIEF_AT and "status_reason" in task:
        task["said"] = said.served(
            task["status_reason"],
            task.get("reason_kind"),
            task.get("reason_facts"),
            autonomy,
            raw_by=task.get("reason_author"),
        )
        said.link_pull(task["said"], task.get("pr_url"))


def _starts(task: dict) -> dict | None:
    """What a queued task nothing holds waits for, as a person reads it (said.py WAITS `next`); None for a held
    task, whose hold says it, and for a task in any other status."""
    if task.get("status") != "queued" or task.get("held"):
        return None
    return said.waits_served("", "next")


def _manager_raise(task: dict) -> dict | None:
    """Whether the Task Manager is about to raise this task's limit, for the budget hold to say so
    (raise_limit.for_page). None when it will not, or the rule cannot be read: the hold then asks as before."""
    from meta_harness.supervisor.remedies import raise_limit

    return _page_read(
        task,
        "task %s: whether the Task Manager raises its limit could not be read",
        lambda: raise_limit.for_page(task, _goal_of(task)),
        None,
    )


def _count(n: int, noun: str) -> str:
    """A count with its noun, such as "1 attempt" or "2 attempts"."""
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _choosable(task: dict, number: int) -> None:
    """Refuses a pick of an attempt the task does not have, and of one it does not wait on: a sent-back task also
    lists its earlier attempts, and a pick of one of them would leave the task waiting.

    Raises:
        YoursToFix: The task waits on a pick and names its attempts, and number is not one of them. With none named,
            the number is below 1 or above the task's attempts.
    """
    facts = task.get("reason_facts") or {}
    waiting = facts.get("attempts") if task.get("reason_kind") == "attempts_to_pick" else None
    if isinstance(waiting, list) and waiting:
        if number not in waiting:
            *rest, last = [str(n) for n in waiting]
            listed = f"{', '.join(rest)} and {last}" if rest else last
            raise errors.YoursToFix(f"the task waits on attempts {listed}. Pick one of those")
        return
    have = task.get("attempts") or 1
    if not 1 <= number <= have:
        raise errors.YoursToFix(f"the task has {_count(have, 'attempt')}. Pick a number from 1 to {have}")


def _has_round(task: dict, recorded: list[dict], round_no: int) -> None:
    """Refuses a review round the task does not have: the rounds the task's reviews list shows.

    Raises:
        YoursToFix: round_no is not one of the task's review rounds.
    """
    rounds = [one["round"] for one in reviews.rounds(task, recorded)]
    if round_no not in rounds:
        has = "no review rounds yet" if not rounds else _count(len(rounds), "review round")
        raise errors.YoursToFix(f"the task has {has}. Pick a round that the task's reviews list")


# The moves that approve a change the task holds: its merge, a held review's verdict, and its workflow change's push.
# Their routes load the task to approve it (store.get_to_approve), so one who may approve its changes and not change
# it is offered these alone (_for_reader).
APPROVAL_MOVES = frozenset(
    {
        "merge",
        "resolve_and_merge",
        "merge_as_is",
        "proceed_review",
        "take_over_review",
        "give_verdict",
        "release_review",
        "approve_workflow_change",
    }
)


# The moves that bring a task's change into its repo: its merge, and its workflow change's push.
LANDS = frozenset({"merge", "resolve_and_merge", "merge_as_is", "approve_workflow_change"})


def _for_reader(standing: dict | None, task: dict) -> dict | None:
    """The task's standing with the moves its reader may make, by their level for it (`access`): every move for one
    who may change it (`mine`), only the moves that approve (APPROVAL_MOVES) for one who may approve its changes, and
    none for anyone else, such as a sysadmin reading another user's task, so its page draws none of its buttons. What
    it says stays."""
    if standing is None or task["mine"]:
        return standing
    kept = [move for move in standing.get("moves") or [] if move in APPROVAL_MOVES]
    if task.get("access") != access_levels.APPROVE or not kept:
        return {**standing, "moves": [], "recommended": None, "labels": {}}
    labels = {move: label for move, label in (standing.get("labels") or {}).items() if move in kept}
    recommended = standing.get("recommended") if standing.get("recommended") in kept else None
    return {**standing, "moves": kept, "recommended": recommended, "labels": labels}


# The moves that open the page where a sysadmin gives what a task waits for (rules.FOR_SYSADMIN).
SYSADMINS_MOVES = ("install_app", "open_pull_request")
# Who has the next step of such a task, as anyone else reads it.
SYSADMIN = "sysadmin"


def _sysadmins_step(kept: dict | None, served: dict | None) -> dict | None:
    """The task's standing (`kept`, as its reader may act on it) when what it waits for is a sysadmin's to give. A
    sysadmin gets the move that opens where, whoever owns the task. Anyone else reads that a sysadmin has the next
    step. They keep the moves that work after it, such as Retry, and none is marked as the one to press. served: before
    the reader's level took moves away."""
    if kept is None or served is None or kept.get("situation") not in rules.FOR_SYSADMIN or owners.asking() is None:
        return kept
    if owners.asking_admin():
        offered = [move for move in served["moves"] if move in kept["moves"] or move in SYSADMINS_MOVES]
        recommended = served["recommended"] if served["recommended"] in offered else None
        labels = {move: label for move, label in served["labels"].items() if move in offered}
        return {**kept, "moves": offered, "recommended": recommended, "labels": labels}
    return {
        **kept,
        "moves": [move for move in kept["moves"] if move != "install_app"],
        "recommended": None,
        "step": {**kept["step"], "owner": SYSADMIN},
        "panel": said.panel(kept.get("said"), SYSADMIN),
    }


def _approvers_only(standing: dict | None, task: dict) -> dict | None:
    """The task's standing without its merges, for a reader who may not merge a change to Muxxy's own repo
    (`approval`): its author keeps every other move."""
    if standing is None or not task["approval"] or task["approval"]["merges"]:
        return standing
    kept = [move for move in standing.get("moves") or [] if move not in LANDS]
    labels = {move: label for move, label in (standing.get("labels") or {}).items() if move not in LANDS}
    recommended = standing.get("recommended")
    return {
        **standing,
        "moves": kept,
        "labels": labels,
        "recommended": recommended if recommended not in LANDS else (kept[0] if kept else None),
    }


def create_app(
    events: Events,
    database_url: str | None = None,
    caller_keys: dict[str, str] | None = None,
    service_keys: dict[str, str] | None = None,
    # Hear the event log (events/following.py), as a served task service does. Without it this copy keeps no answer
    # that an event would drop.
    follow: bool = False,
) -> FastAPI:
    callers = caller_keys if caller_keys is not None else auth.keys_from_env("MH_TASK_API_KEYS")
    services = service_keys if service_keys is not None else auth.keys_from_env("MH_SERVICE_KEYS")
    if not callers and not services:
        raise RuntimeError("set MH_TASK_API_KEYS or MH_SERVICE_KEYS: the Task API refuses to run without keys")
    local_repos.check_settings()
    # The supervisor runs here, and asks a model with a prompt from config/prompts.
    prompts.check_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.pool = db.pool(database_url)
        # What this copy hears drops its kept answers, so the run times kept for a sort stay until a run ends.
        hearing = following.start("task service", clients.events("task")) if follow else None
        try:
            yield
        finally:
            await passes.ended(hearing)
            app.state.pool.close()

    # Every route is held to the access table (auth.held_to_table).
    app = FastAPI(title="meta-harness task service", lifespan=lifespan, dependencies=[Depends(auth.held_to_table)])
    said.install_scrubber(app)
    spoken.register(app, "tasks")
    # Every task's run times, kept until a run ends, for the sort by running time (run_times.Kept).
    ran = run_times.Kept(events)

    def within_ceiling(max_usd: Decimal | None) -> None:
        """Refuse a spend limit above the task policy's ceiling for one task, naming the ceiling."""
        from meta_harness.config import store as config_store

        ceiling = config_store.task_spend_ceiling()
        if max_usd is not None and max_usd > ceiling:
            raise errors.YoursToFix(
                f"max_usd {max_usd} is above {display.money(ceiling)}, the most one task may spend "
                "(the task policy's max_task_usd). Set a lower limit, or have a sysadmin raise max_task_usd"
            )

    # Who is calling (meta_harness/inbound.py): a console user the edge names, or one a service calls for, is
    # held to the tasks of their own goals from here on.
    caller = inbound.identify(services, callers)

    def service_only(who: Caller = Depends(caller)) -> Caller:
        """A control-plane service acting for itself. The edge also holds a service key, and names the signed-in
        user's role on everything it forwards (X-MH-Role), which no service does: a request that carries a role
        came from a browser, and is refused here whether or not the edge's own list of such calls has it."""
        if not who.service or who.from_browser:
            raise inbound.NotAllowed("only Muxxy's own services may do this")
        return who

    def visible(task: dict, who: Caller) -> dict:
        if not who.service and task["caller"] != who.label:
            raise errors.NotThere("no such task")
        return task

    def person_asking(who: Caller) -> str | None:
        """The person a request is made by or for: the console user it names, or a caller's own key. None for a service
        acting for itself."""
        return owners.asking() or (None if who.service else who.actor)

    def tell_stop(task_id: str, stop: int, what: str, actor: str) -> None:
        """Says that something was noted on a task's stop, once that is saved."""
        events.emit("task_stop_changed", {"stop": str(stop), "what": what}, task_id=task_id, actor=actor)

    def emit_status(task: dict, previous: str, actor: str) -> None:
        impact.tell(events, task)
        if task["status"] != previous:
            if task["status"] in LOGGED_STATUSES:
                # A task's state, which its page shows: INFO with no problem mark, so System health, which lists
                # Muxxy's own errors, never lists it. The workflow's log names a bug in Muxxy itself.
                if task["status"] == "failed":
                    log.info("task %s failed (was %s): %s", task["id"], previous, task["status_reason"])
                else:
                    log.info("task %s is %s (was %s): %s", task["id"], task["status"], previous, task["status_reason"])
            cause, next_step = said.failure(task) if task["status"] == "failed" else (None, None)
            events.emit(
                "task_status_changed",
                {
                    "from": previous,
                    "to": task["status"],
                    "reason": task["status_reason"],
                    "reason_kind": task.get("reason_kind"),
                    "reason_facts": task.get("reason_facts"),
                    "said": task.get("said"),
                    "cause": cause,
                    "next": next_step,
                    "summary": explain.stop_title(task),
                },
                task_id=task["id"],
                actor=actor,
                # The version that carries the change's kind, facts, reader words, failure diagnosis (said.py) and
                # the title of the step a review loop stopped at (explain.stop_title).
                schema_version=5,
            )

    @app.get(
        "/health",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "Only probes call it, to see that the task service and its database answer.", never=spoken.Never.PROGRAM
            )
        ),
    )
    def health() -> dict[str, str]:
        with app.state.pool.connection() as conn:
            conn.execute("SELECT 1")
        return {"status": "ok"}

    def check_repos(body: TaskIn) -> None:
        """Refuse a local repo or read that is not approved, and a read that has no checkout folder of its own."""
        # The run service clones and pushes to a local repo on its host, so only a vouched-for path is taken. A
        # repo the task reads is cloned the same way, under the same rules.
        for name in [body.repo, *body.reads]:
            if local_repos.is_local(name) and not local_repos.allowed(name):
                raise errors.YoursToFix(local_repos.refusal(name))
        # Each read is cloned at /repos/<its checkout name>, so a name must be a repo's, and two must not share one.
        where: dict[str, str] = {}
        for read in body.reads:
            name = code_hosts.checkout_name(read)
            if name is None:
                raise errors.YoursToFix(
                    f"{read!r} is not a repo to read. Name it as owner/name, or as the path of a local bare repo"
                )
            if (other := where.setdefault(name.lower(), read)) != read:
                raise errors.YoursToFix(f"{other} and {read} would be read in the same folder: name one of them")

    @app.post(
        "/v1/tasks",
        status_code=201,
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "A task takes a repo, a description and checks, more than anyone can say in a sentence. Muxxy makes tasks from a goal's issues."
            )
        ),
    )
    async def submit(body: TaskIn, response: Response, who: Caller = Depends(caller)) -> dict:
        return await noted.started(events, lambda: take_in(body, response, who))

    def take_in(body: TaskIn, response: Response, who: Caller) -> dict:
        within_ceiling(body.max_usd)
        check_repos(body)
        if not who.service:
            # A caller's key is not the planner's. It names a repo only from the registry, the deployment's own
            # list of where it works, and it puts no task into a goal: a goal's budget and limits are its own.
            from meta_harness.planner import repos

            for name in [body.repo, *body.reads]:
                if not local_repos.is_local(name) and repos.get(name) is None:
                    raise errors.YoursToFix(
                        f"{name} is not in the repo registry. Add it on the console's Repos page, or name "
                        "one that is there"
                    )
            if body.goal_id:
                raise errors.YoursToFix(
                    "goal_id is the planner's to set. Leave it out; to add work to a goal, give its issue "
                    "the goal's label"
                )
        renewed = None
        added: list[trust.Added] = []
        with app.state.pool.connection() as conn:
            new = body.new()
            task, created = store.create(conn, who.label, new, internal=who.service)
            # The issue has a task already. One that ended with no pull request is made over from what
            # is submitted now, for a control-plane service (the planner taking the issue in again).
            if not created and who.service:
                if task["status"] in store.RENEWABLE:
                    refreshing.require_start(conn, task)
                with conn.transaction():
                    if body.renews == "retake":
                        seen = _seen(body.seen) or Seen.of(task)
                        start = checked.check(conn, task["id"], steps.RUN_FROM_START, who.actor, seen)
                        renewed = store.renew(conn, start, new, person_asking(who))
                    else:
                        renewed = store.renew_decided(conn, task["id"], new, who.actor, person_asking(who))
                    if renewed:
                        added = approving.left(conn, task["id"], who.actor)
        if renewed:
            trust.tell(events, added)
            task, previous = renewed
            emit_status(task, previous, who.actor)
            events.emit(
                "task_retried",
                {
                    "action": "retry",
                    "resume": task["resume"],
                    "max_usd": task["max_usd"],
                    "retries": task["retries"],
                    "renewed": True,
                },
                task_id=task["id"],
                actor=who.actor,
            )
            response.status_code = 200
            return task
        if created:
            events.emit(
                "task_created",
                {
                    "external_ref": task["external_ref"],
                    "repo": task["repo"],
                    "task_type": task["task_type"],
                    "status": task["status"],
                    "goal_id": task["goal_id"],
                    "parent_task_id": task["parent_task_id"],
                },
                task_id=task["id"],
                actor=who.actor,
            )
        else:
            response.status_code = 200
        return task

    @app.post("/v1/tasks/{task_id}/reopen")
    def reopen(task_id: str, body: TaskIn, who: Caller = Depends(service_only)) -> dict:
        """Put a closed task back in the queue from its issue's current text, as the planner does when a watched
        issue is opened again. The task keeps its id and external ref. 409 for a task that is not closed."""
        within_ceiling(body.max_usd)
        check_repos(body)
        with app.state.pool.connection() as conn:
            refreshing.require_start(conn, store.get(conn, task_id))
        with app.state.pool.connection() as conn, conn.transaction():
            task, previous = store.reopen(conn, task_id, body.new(), who.actor)
            added = approving.left(conn, task_id, who.actor)
        trust.tell(events, added)
        emit_status(task, previous, who.actor)
        return row(task)

    def rows(tasks: list[dict]) -> list[dict]:
        """Each task as every page shows it, from its stored row. The list and the task's own read both serve
        this and nothing else builds it, so a page that reads one task can put its row into every list that
        holds the task. Call it after the caller's database block: it takes a connection of its own and gives
        it back before it reads the run events, so no connection waits on the event service."""
        with app.state.pool.connection() as conn:
            # Why the scheduler holds a queued task, from the scheduler's own record of it.
            held = holds.for_tasks(conn, [t["id"] for t in tasks if t["status"] == "queued"])
            levels = shown.goal_autonomies(conn, [str(t.get("goal_id") or "") for t in tasks])
            level = {t["id"]: levels.get(str(t.get("goal_id") or "")) for t in tasks}
            # What whoever asks may do with each task: change, approve or read, by its goal (owners.py), and whether
            # they see what it spent. A task with no goal is the deployment's, and only an admin or a service reads it.
            access = owners.accesses(conn, [str(t.get("goal_id") or "") for t in tasks])
            loose = owners.loose()
            # Who has each task, from the supervisor's own record of it. A closed task is nobody's.
            standings = standing.for_tasks(
                conn, [t["id"] for t in tasks if t["status"] != "closed"], {k: v for k, v in level.items() if v}
            )
            # What a parked change to Muxxy's own repo waits for, and what whoever asks may do about it.
            waits = approving.offered(conn, tasks)
            for task in tasks:
                goal_id = str(task.get("goal_id") or "")
                task["access"] = (
                    (access[goal_id].level if goal_id in access else access_levels.READ) if goal_id else loose
                )
                task["held"] = held.get(task["id"])
                task["starts"] = _starts(task)
                # Whether the reader may change it: whoever may change its goal, and for a task of no goal whoever reads
                # it, an admin or a service.
                task["mine"] = task["access"] == access_levels.CHANGE
                task["approval"] = waits.get(task["id"])
                served = stands(task, standings.get(task["id"]), level[task["id"]])
                task["standing"] = _approvers_only(_sysadmins_step(_for_reader(served, task), served), task)
                # Its run ended at its pull request, so Clear takes it off the lists (the route's own rule).
                task["clearable"] = task["status"] in CLEARABLE
            # The one status each shows on every page (shown.py), from the fields above and its goal's status.
            shown.mark(conn, tasks)
        ran = run_times.for_tasks(events, [t["id"] for t in tasks])
        for task in tasks:
            task.update(ran[task["id"]])
        # A task of a goal whose spend stays its owner's shows anyone else none of it (access_levels.py).
        hidden = {goal_id for goal_id, found in access.items() if not found.spend}
        owners.hide_spend(tasks, hidden, key="goal_id")
        return tasks

    approving = approval_api.Approvals(app, events, visible)

    def row(task: dict) -> dict:
        """The task's row as it stands once a person's send is done, for the send's answer: a page shows the
        answer and reads nothing again."""
        return rows([task])[0]

    def run_events(task_id: str) -> list[dict]:
        """Every run_prompt and attempt_finished of the task, for whether a run is in progress (steering)."""
        return pages.every(events.read, task_id=task_id, event_type=",".join(steering.EVENT_TYPES))

    def by_run_time(
        conn: psycopg.Connection,
        owner: str | None,
        statuses: list[str] | None,
        goal_id: str | None,
        limit: int,
        offset: int,
        descending: bool,
        pr: bool | None,
        q: str | None,
        waiting: bool | None,
        smoke: bool,
        has_it: str | None,
        filters: dict,
        brief: bool = False,
    ) -> tuple[list[dict], int]:
        """One page of the tasks the filters match, sorted by the seconds each has run. The event service holds
        run times, so the whole matching list is ordered here, then only the page's rows are read in full."""
        matched = store.matching_ids(conn, owner, statuses, goal_id, pr, q, waiting, smoke, has_it, **filters)

        def every_task() -> list[str]:
            with app.state.pool.connection() as every:
                return store.matching_ids(every, owner, None, None, smoke=True)

        read = ran.get(owner, every_task)
        now = datetime.now(timezone.utc)
        ordered = sorting.by_value(matched, lambda i: run_times.seconds_run(read.get(i), now), descending)
        page = ordered[offset : offset + limit]
        found, _ = store.list_tasks(conn, owner, None, None, max(len(page), 1), smoke=True, ids=page, brief=brief)
        by_id = {task["id"]: task for task in found}
        return [by_id[i] for i in page if i in by_id], len(matched)

    @app.get(
        "/v1/tasks",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "The Tasks page filters, sorts and pages this list. Muxxy says the tasks that changed last, or those at one stage.",
                answered_by="task",
            )
        ),
    )
    def find_or_list(
        external_ref: str | None = None,
        status: str | None = None,
        stage: str | None = Query(default=None, pattern=STAGE_LIST),
        goal_id: str | None = None,
        pr: bool | None = None,
        q: str | None = Query(default=None, max_length=200),
        waiting: bool | None = None,
        smoke: bool = False,
        has_it: Literal["operator", "supervisor", "workflow", "scheduler", "planner", "outside"] | None = None,
        ids: str | None = Query(default=None, max_length=8000),
        goal_ids: str | None = Query(default=None, max_length=8000),
        limit: int = Query(100, ge=1, le=1000),
        offset: int = Query(0, ge=0),
        sort: Literal["title", "status", "why_waiting", "repo", "pull_request", "running_time", "last_updated"]
        | None = None,
        descending: bool = False,
        brief: bool = False,
        who: Caller = Depends(caller),
    ) -> dict:
        owner = None if who.service else who.label
        with app.state.pool.connection() as conn:
            if external_ref is not None:
                found = store.find(conn, owner, external_ref)
                shown.mark(conn, [found])
                return found
            statuses = status.split(",") if status else None
            # Who has a task is who its page says (moves.has_it), not only who its record names.
            claimed = claims_passed(conn) if has_it else None
            filters = {
                "stages": stage.split(",") if stage else None,
                "claimed": claimed,
                # Comma-separated task ids: only these. Empty: none.
                "ids": [i for i in ids.split(",") if i] if ids is not None else None,
                # Comma-separated goal ids: only their tasks. Empty: none.
                "goal_ids": [i for i in goal_ids.split(",") if i] if goal_ids is not None else None,
            }
            if sort == store.RUN_TIME_SORT:
                tasks, total = by_run_time(
                    conn,
                    owner,
                    statuses,
                    goal_id,
                    limit,
                    offset,
                    descending,
                    pr,
                    q,
                    waiting,
                    smoke,
                    has_it,
                    filters,
                    brief,
                )
            else:
                tasks, total = store.list_tasks(
                    conn,
                    owner,
                    statuses,
                    goal_id,
                    limit,
                    offset,
                    pr,
                    q,
                    waiting,
                    smoke,
                    has_it,
                    sort=sort,
                    descending=descending,
                    brief=brief,
                    **filters,
                )
        # brief: each task's own facts alone, for a service that counts many, not what a page adds to a task (rows).
        # rows also leaves out the spend a reader may not see, so a brief task holds none (store.BRIEF).
        return {"tasks": tasks if brief else rows(tasks), "total": total, "offset": offset, "limit": limit}

    @app.get("/v1/tasks/health-impact")
    def impacts(ids: str | None = Query(None, max_length=8000), who: Caller = Depends(service_only)) -> dict:
        """All current blocks, or named tasks including the revision that released a block."""
        with app.state.pool.connection() as conn:
            return {"tasks": impact.current(conn, ids.split(",") if ids is not None else None)}

    @app.get("/v1/tasks/unnamed")
    def unnamed(limit: int = Query(60, ge=1, le=200), who: Caller = Depends(service_only)) -> dict:
        """The newest tasks with no short name yet, for the planner to name, and the names their goals have."""
        with app.state.pool.connection() as conn:
            found, taken = store.unnamed(conn, limit)
        return {"tasks": found, "taken": taken}

    @app.get(
        "/v1/tasks/{task_id}",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Says a task's status, why it waits, its pull request and what it spent.",
                (
                    "how is the task doing",
                    "what is the status of the task",
                    "show the task",
                ),
                takes={"task_id": spoken.Input.task()},
            )
        ),
    )
    def read(task_id: str, who: Caller = Depends(caller)) -> dict:
        """The task as every list shows it (rows), with `retry`, the retry Muxxy will make by itself."""
        with app.state.pool.connection() as conn:
            found = visible(store.get(conn, task_id), who)
        [task] = rows([found])
        return task

    @app.get(
        "/v1/tasks/{task_id}/seed",
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "Only the run service reads it: the text that a document fix's first commit adds.",
                never=spoken.Never.PROGRAM,
            )
        ),
    )
    def read_seed(task_id: str, who: Caller = Depends(caller)) -> dict:
        """The text a document fix's first commit adds (`seed`, None for any other task), read apart from the task's row,
        which every list of tasks carries."""
        with app.state.pool.connection() as conn:
            visible(store.get(conn, task_id), who)
            return {"seed": store.seed(conn, task_id)}

    @app.post(
        "/v1/tasks/{task_id}/cancel",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Cancels the task, so no more runs start for it. Its pull request stays open.",
                (
                    "cancel the task",
                    "stop the task for good",
                    "cancel this task and its runs",
                ),
                takes={"task_id": spoken.Input.task()},
            )
        ),
    )
    def cancel(task_id: str, body: CancelIn | None = None, who: Caller = Depends(caller)) -> dict:
        asked = body or CancelIn()
        reason = asked.reason
        person = person_asking(who)
        by = asked.ended_by or (stops.GOAL if asked.goal_ended else stops.MUXXY)
        if who.from_browser or not who.service:
            by = stops.PERSON
        # The person who canceled it, or who canceled or paused its goal.
        named = person or who.actor if by == stops.PERSON else person if by == stops.GOAL else None
        ended = stops.Ended(by, named)
        with app.state.pool.connection() as conn:
            visible(store.get_to_change(conn, task_id), who)
            with conn.transaction():
                task, previous = store.request_cancel(conn, task_id, reason, asked.goal_ended, ended)
                added = approving.left(conn, task_id, who.actor)
        trust.tell(events, added)
        emit_status(task, previous, who.actor)
        if task["status"] != "canceled":
            events.emit("task_cancel_requested", {"reason": reason}, task_id=task_id, actor=who.actor)
        return row(task)

    @app.post(
        "/v1/tasks/{task_id}/attempts",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Runs a task that has not started as several attempts at once, for you to compare and pick one.",
                (
                    "run the task as three attempts",
                    "try the task several times at once",
                    "make two attempts of the task",
                ),
                takes={"task_id": spoken.Input.task(), "count": spoken.Input.number()},
            )
        ),
    )
    def attempts(task_id: str, body: AttemptsIn, who: Caller = Depends(caller)) -> dict:
        """Run a task that has not started as several attempts at once, on its tier's candidates, for the operator
        to compare and pick one."""
        with app.state.pool.connection() as conn:
            visible(store.get_to_change(conn, task_id), who)
            task = store.set_attempts(conn, task_id, body.count)
        return row(task)

    @app.post(
        "/v1/tasks/{task_id}/messages",
        status_code=202,
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Sends the task's agent a message, or picks one of its attempts by number, or pauses, resumes or stops its run after this turn.",
                (
                    "tell the task's agent to add a test",
                    "use the second attempt",
                    "pick attempt three for the task",
                    "pause the task's run",
                    "stop the task's run after this turn",
                ),
                takes={
                    "task_id": spoken.Input.task(),
                    "text": spoken.Input.words(),
                    "when": spoken.Input.choice(
                        spoken.Choice(("now", "at its next turn", "tell it"), "next_turn"),
                        spoken.Choice(("when it stops", "before it stops"), "after_stop"),
                        spoken.Choice(("pick an attempt", "use an attempt", "choose an attempt"), "choose"),
                        spoken.Choice(("pause",), "pause"),
                        spoken.Choice(("resume",), "resume"),
                        spoken.Choice(("stop after this turn",), "stop"),
                    ),
                },
            )
        ),
    )
    def message(task_id: str, body: MessageIn, who: Caller = Depends(caller)) -> dict:
        """An operator's message to a running task, or stop after the current turn. The scheduler hands it to the
        task's RunTask workflow, which gives it to the run in progress."""
        if body.when == "budget":
            raise errors.YoursToFix("answer a budget hold with POST /v1/tasks/{id}/budget")
        if body.when == "review":
            raise errors.YoursToFix("answer a held review with POST /v1/tasks/{id}/reviews/...")
        if body.when not in ("stop", "pause", "resume") and not body.text.strip():
            raise errors.YoursToFix("a message needs text. Write what to tell the run, then send it")
        if body.when == "choose" and not body.text.strip().isdigit():
            raise errors.YoursToFix("choose names the attempt's number")
        with app.state.pool.connection() as conn:
            task = visible(store.get_to_change(conn, task_id), who)
            if body.when == "choose":
                _choosable(task, int(body.text.strip()))
        # Only a steer reads the run events, after the block above: pause, resume and choose reach the task while
        # the event service is down, and no connection waits on it.
        steering.refuse_without_run(task, body.when, lambda: run_events(task_id))
        with app.state.pool.connection() as conn, conn.transaction():
            queued = store.add_message(conn, task_id, body.text.strip(), body.when, who.actor)
            ended = "" if body.when in WORDLESS else approving.ended_by(conn, task_id, who, "sent its run a message")
        approving.tell_ended(task_id, ended, who.actor)
        if queued["deliver"] == "choose":
            events.emit(
                "attempt_chosen",
                {"message_id": queued["id"], "attempt": int(queued["body"])},
                task_id=task_id,
                actor=who.actor,
            )
        else:
            events.emit(
                "operator_message",
                {"message_id": queued["id"], "text": queued["body"], "when": queued["deliver"]},
                task_id=task_id,
                actor=who.actor,
            )
        return {"message_id": queued["id"], "when": queued["deliver"]}

    questions.routes(app, events, caller, visible)

    def requeue(
        task_id: str,
        action: str,
        max_usd: Decimal | None,
        who: Caller,
        complexity: str | None = None,
        press: approval_api.Press | None = None,
    ) -> dict:
        """press: a person's Merge on a change to Muxxy's own repo, held to who may make it (approval_api.py)."""
        # These are a person's moves: they start a new count of what the task spent, and a person's merge is
        # the approval of a held change. A service acting for itself, under its own name or none, has /drive,
        # which carries the spend over and leaves the security review in place.
        from meta_harness.run_service import task_activities

        if who.service and owners.asking() is None:
            raise inbound.NotAllowed(
                f"{action} is a person's move, and {who.actor!r} is a service. "
                "Send the task back with `POST /v1/tasks/{id}/drive`"
            )
        with app.state.pool.connection() as conn:
            # A person's merge approves the change its pull request holds; a retry or a start-over changes the task.
            load = store.get_to_approve if action == "merge" else store.get_to_change
            found = visible(load(conn, task_id), who)
            if action in ("retry", "restart") and _fix_left(found):
                raise errors.NotNow(said.FIX_TASK_LEFT)
            refreshing.require_start(conn, found)
        # Everything that reads another system or the settings comes before the lock.
        limits = task_activities.limits() if action == steps.RETRY and max_usd is not None else None
        waits = refreshing.ahead(found, action, person=True)
        added: list[trust.Added] = []
        ended = ""
        with app.state.pool.connection() as conn:
            with conn.transaction():
                seen = press.seen if press is not None else Seen.of(found)
                start = checked.check(conn, task_id, action, who.actor, seen)
                task, previous = store.requeue(conn, start, max_usd, complexity, limits, waits)
                if press is not None:
                    press.keep(conn)
                elif action == "restart":
                    added = approving.left(conn, task_id, who.actor)
                elif action == "retry":
                    ended = approving.ended_by(conn, task_id, who, "sent it back to its run")
        trust.tell(events, added)
        approving.tell_ended(task_id, ended, who.actor)
        if press is not None:
            press.tell(events, who.actor)
        emit_status(task, previous, who.actor)
        if action == "restart":
            restarted = {"max_usd": task["max_usd"], "retries": task["retries"], "pr_url": task.get("pr_url") or ""}
            events.emit("task_restarted", restarted, task_id=task_id, actor=who.actor)
            return row(task)
        retried = {"action": action, "resume": task["resume"], "max_usd": task["max_usd"], "retries": task["retries"]}
        events.emit("task_retried", retried, task_id=task_id, actor=who.actor)
        return row(task)

    async def sent_back(task_id: str, action: str, body: RetryIn, who: Caller) -> dict:
        def start() -> dict:
            within_ceiling(body.max_usd)
            return requeue(task_id, action, body.max_usd, who, body.complexity)

        return await noted.started(events, start)

    @app.post(
        "/v1/tasks/{task_id}/restart",
        status_code=202,
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Closes the task's pull request and runs the task again from the latest code.",
                (
                    "start the task over",
                    "restart the task from main",
                    "run the task again from scratch",
                ),
                takes={"task_id": spoken.Input.task(), "max_usd": spoken.Input.amount()},
            )
        ),
    )
    async def restart(task_id: str, body: RetryIn | None = None, who: Caller = Depends(caller)) -> dict:
        """Start a task with a pull request over: back to the queue, where its workflow closes the pull request
        with a comment, deletes its branch and runs the task fresh from the current base. From ready,
        review_unresolved, failed or canceled. Its runs start from nothing spent, against max_usd when given."""
        return await sent_back(task_id, "restart", body or RetryIn(), who)

    @app.post(
        "/v1/tasks/{task_id}/retry",
        status_code=202,
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Sends the task back to the queue to run again.",
                (
                    "retry the task",
                    "run the task again",
                    "send the task back to the queue",
                ),
                takes={"task_id": spoken.Input.task(), "max_usd": spoken.Input.amount()},
            )
        ),
    )
    async def retry(task_id: str, body: RetryIn | None = None, who: Caller = Depends(caller)) -> dict:
        """Send a ready, review_unresolved, failed or canceled task back to the queue. With a pull request it resumes
        at the review loop (or closes, when the pull request has merged); without one it starts a new first run.
        Its runs start from nothing spent, against max_usd when given. complexity high: on a stronger model."""
        return await sent_back(task_id, "retry", body or RetryIn(), who)

    @app.post(
        "/v1/tasks/{task_id}/merge",
        status_code=202,
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Merges the task's pull request once its checks pass.",
                (
                    "merge the task",
                    "merge the task's pull request",
                    "land the task's change",
                ),
                takes={"task_id": spoken.Input.task()},
            )
        ),
    )
    async def merge(task_id: str, body: approval_api.PressIn | None = None, who: Caller = Depends(caller)) -> dict:
        """Ask for a ready or review_unresolved task's pull request to be merged: through the merge queue, as an
        auto-merge would, whatever its goal's auto_merge says, then the wait for the merge commit's checks. A
        person's merge is theirs at any hour: only Muxxy's own merge of a System health fix waits for off hours
        (supervisor/rules.py). On Muxxy's own repo it is the approval of a change that waits for one, so only someone
        who may approve that change may press it (approval_api.py)."""
        if who.service and owners.asking() is None:
            return requeue(task_id, "merge", None, who)
        press = await approving.pressing(task_id, who, approval_api.MERGE, (body or approval_api.PressIn()).head)
        return await noted.started(events, lambda: requeue(task_id, "merge", None, who, None, press))

    approval_api.register(app, events, caller, approving, row, emit_status)

    def review_word(task_id: str, word: str, who: Caller, round_no: int | None = None) -> dict:
        """A person's decision on the review a task holds for them: dismiss a finding, or send the change to its fix
        run now. A decision on the change its pull request holds, as its merge is, so whoever may approve the goal's
        changes may make it (store.get_to_approve)."""
        with app.state.pool.connection() as conn:
            task = visible(store.get_to_approve(conn, task_id), who)
            approving.may_review(conn, task_id, who)
        if round_no is not None and task["status"] == "running" and task["waiting_on"] == "review":
            with inbound.reading("the task's events", "Reload to try again"):
                recorded = pages.every(events.read, task_id=task_id, event_type=",".join(reviews.SHOWN_EVENT_TYPES))
            _has_round(task, recorded, round_no)
        with app.state.pool.connection() as conn:
            return store.review_word(conn, task_id, word, who.actor)

    @app.post(
        "/v1/tasks/{task_id}/reviews/{round_no}/findings/{finding}/dismiss",
        status_code=202,
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Dismisses one finding of a review round the task holds for you, with a reason, so no fix run starts for it.",
                (
                    "dismiss finding two of round one",
                    "drop the first finding of round two",
                    "that finding in round one is wrong",
                ),
                takes={
                    "task_id": spoken.Input.task(),
                    "round_no": spoken.Input.number(),
                    "finding": spoken.Input.number(),
                    "reason": spoken.Input.words(),
                },
            )
        ),
    )
    def dismiss_finding(
        task_id: str, round_no: int, finding: int, body: DismissIn, who: Caller = Depends(caller)
    ) -> dict:
        """Dismiss one finding (numbered from 1) of the review a task holds for an operator, with why: the fix
        run is not asked for it. With every finding dismissed, the round counts as clean."""
        if finding < 1:
            raise errors.YoursToFix("findings are numbered from 1")
        reason = " ".join(body.reason.split())
        task = review_word(task_id, f"dismiss:{round_no}:{finding}:{reason}", who, round_no)
        dismissed = {"round": round_no, "finding": finding, "reason": reason}
        events.emit("finding_dismissed", dismissed, task_id=task_id, actor=who.actor)
        return row(task)

    def operator_review(task_id: str, who: Caller, change, event: str, payload: dict) -> dict:
        """A person's review of the task's pull request in the agent's place: they take it over, give it back, or
        send the change back to its fix run with their findings, or pass it. An approval of the change, so whoever
        may approve it may do it (store.get_to_approve)."""
        with app.state.pool.connection() as conn, conn.transaction():
            visible(store.get_to_approve(conn, task_id), who)
            if event != "operator_review_released":
                approving.may_review(conn, task_id, who)
            task = change(conn)
            if payload.get("findings"):
                approving.steered(conn, task_id, who)
        events.emit(event, payload, task_id=task_id, actor=who.actor)
        return row(task)

    @app.post(
        "/v1/tasks/{task_id}/review/claim",
        status_code=202,
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Takes over the review of the task's pull request. The round then waits for your verdict.",
                (
                    "take over the task's review",
                    "I will review the task's pull request",
                    "claim the review of the task",
                ),
                takes={"task_id": spoken.Input.task()},
            )
        ),
    )
    def claim_review(task_id: str, who: Caller = Depends(caller)) -> dict:
        """Take the review of a running task's pull request over. The agent's review still finishes, and the
        round then waits for this operator's verdict. The first claim wins; another operator's is refused,
        naming who holds it."""
        return operator_review(
            task_id, who, lambda conn: store.claim_review(conn, task_id, who.actor), "operator_review_claimed", {}
        )

    @app.post(
        "/v1/tasks/{task_id}/review/release",
        status_code=202,
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Gives a claimed review back, so the round goes by the agent's verdict.",
                (
                    "give the task's review back",
                    "release my review of the task",
                    "let the agent decide the review",
                ),
                takes={"task_id": spoken.Input.task()},
            )
        ),
    )
    def release_review(task_id: str, who: Caller = Depends(caller)) -> dict:
        """Give a claimed review back: the round decides on the agent's verdict."""
        return operator_review(
            task_id,
            who,
            lambda conn: store.end_review_claim(conn, task_id, who.actor, "release"),
            "operator_review_released",
            {},
        )

    @app.post(
        "/v1/tasks/{task_id}/review/verdict",
        status_code=202,
        openapi_extra=spoken.route(
            spoken.Unspoken(
                "A verdict names the findings to keep and holds findings a person writes, so a person gives it on the task's page."
            )
        ),
    )
    def review_verdict(task_id: str, body: VerdictIn, who: Caller = Depends(caller)) -> dict:
        """The verdict of the operator who holds the review, once the agent's review has finished: which of the
        agent's findings they keep (numbered from 1) and their own. With none of either the round is clean;
        otherwise the fix run is asked for them. Posted on the pull request under the operator's name."""
        if body.verdict == "clean" and (body.keep or body.findings):
            raise errors.YoursToFix(
                "a clean verdict cannot keep or add a finding. Remove the findings, or choose changes"
            )
        if body.verdict == "changes" and not (body.keep or body.findings):
            raise errors.YoursToFix("a changes verdict needs at least one finding. Keep or add one, or choose clean")
        word = "verdict:" + json.dumps(
            {"keep": sorted(set(body.keep)), "findings": [f.model_dump(exclude_none=True) for f in body.findings]}
        )
        submitted = {"verdict": body.verdict, "kept": len(set(body.keep)), "findings": len(body.findings)}
        return operator_review(
            task_id,
            who,
            lambda conn: store.end_review_claim(conn, task_id, who.actor, word),
            "operator_review_submitted",
            submitted,
        )

    @app.post(
        "/v1/tasks/{task_id}/reviews/{round_no}/proceed",
        status_code=202,
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Ends the review's wait for you, so the fix run starts on the findings left.",
                (
                    "send round two's findings to be fixed",
                    "fix round one's findings now",
                    "go on with round three's findings",
                ),
                takes={"task_id": spoken.Input.task(), "round_no": spoken.Input.number()},
            )
        ),
    )
    def proceed_review(task_id: str, round_no: int, who: Caller = Depends(caller)) -> dict:
        """End the wait on a held review now: its fix run starts with the findings not dismissed, or, with
        none left, the round counts as clean."""
        task = review_word(task_id, f"proceed:{round_no}", who, round_no)
        events.emit("review_proceeded", {"round": round_no}, task_id=task_id, actor=who.actor)
        return row(task)

    @app.post(
        "/v1/tasks/{task_id}/budget",
        status_code=202,
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Checks a task held for budget again, and goes on if the budget allows. It can raise the limit to an amount, or end the task.",
                (
                    "check the task's budget again",
                    "raise the task's spend limit",
                    "end the task held for budget",
                ),
                takes={
                    "task_id": spoken.Input.task(),
                    "action": spoken.Input.choice(
                        spoken.Choice(("raise", "carry on", "check again"), "raise"),
                        spoken.Choice(("end", "stop"), "end"),
                    ),
                    "max_usd": spoken.Input.amount(),
                },
                at_once=True,
                asks_first={"action": ("end",)},
            )
        ),
    )
    def budget(task_id: str, body: BudgetIn, who: Caller = Depends(caller)) -> dict:
        """An operator's answer to a task held for budget: raise its spend limit (or carry on, when its goal's
        budget was raised) or end it. The scheduler hands the answer to the task's workflow."""
        within_ceiling(body.max_usd)
        with app.state.pool.connection() as conn:
            visible(store.get_to_change(conn, task_id), who)
            task = store.decide_budget(conn, task_id, body.action, body.max_usd, who.actor)
        decided = {"action": body.action, "max_usd": str(body.max_usd) if body.max_usd is not None else None}
        events.emit("budget_decision", decided, task_id=task_id, actor=who.actor)
        return row(task)

    @app.get(
        "/v1/tasks/{task_id}/workflow-change",
        openapi_extra=spoken.route(
            spoken.Unspoken("It returns the whole change to the repo's workflow files.", never=spoken.Never.TOO_LONG)
        ),
    )
    def workflow_change(task_id: str, who: Caller = Depends(caller)) -> dict:
        """The change to the repo's workflow files that the task's push waits with: its digest, the files and
        the whole change. 404 when it waits with none."""
        with app.state.pool.connection() as conn:
            visible(store.get(conn, task_id), who)
            change = workflow_changes.waiting(conn, task_id)
        if change is None:
            raise errors.NotThere("the task has no workflow change waiting for approval. Reload the page")
        return change

    @app.post(
        "/v1/tasks/{task_id}/workflow-change/approve",
        status_code=202,
        openapi_extra=spoken.route(
            spoken.Unspoken("A person approves the change on the task's page, where they see its files and digest.")
        ),
    )
    def approve_workflow_change(task_id: str, body: ApproveIn, who: Caller = Depends(caller)) -> dict:
        """A person approves the change they were shown, by its digest, and the task then pushes it. Only the
        person signed in to the console who can see the task: never an API key or a service's own work, since
        the changed workflow runs with the repo's secrets. 409 when the task waits with another change."""
        person = owners.asking()
        if not who.service or not person:
            raise inbound.NotAllowed(
                "only a person signed in to the console can approve a workflow change. Approve it on the task's page"
            )
        with app.state.pool.connection() as conn:
            task = visible(store.get_to_approve(conn, task_id), who)
            approving.may_push_workflow(conn, task)
            change = workflow_changes.approve(conn, task_id, body.digest, person)
            task = store.get(conn, task_id)
        approved = {"digest": body.digest, "files": change["files"]}
        events.emit("workflow_change_approved", approved, task_id=task_id, actor=person)
        return row(task)

    @app.get("/v1/messages/pending")
    def pending(who: Caller = Depends(service_only)) -> dict:
        """Operator messages the scheduler has yet to hand over. Services only."""
        with app.state.pool.connection() as conn:
            return {"messages": store.pending_messages(conn)}

    @app.post("/v1/messages/{message_id}/delivered")
    def delivered(message_id: int, who: Caller = Depends(service_only)) -> dict:
        with app.state.pool.connection() as conn:
            store.mark_delivered(conn, message_id)
        return {"message_id": message_id}

    @app.get(
        "/v1/tasks/{task_id}/reviews",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists the task's review rounds, each with its verdict, its findings and what came next.",
                (
                    "what did the review of the task say",
                    "show the task's review rounds",
                    "how many review rounds has the task had",
                ),
                takes={"task_id": spoken.Input.task()},
            )
        ),
    )
    def task_reviews(task_id: str, who: Caller = Depends(caller)) -> dict:
        """The task's review rounds on its pull request, oldest first, each with what came next."""
        with app.state.pool.connection() as conn:
            task = visible(store.get(conn, task_id), who)
        with inbound.reading("the task's events", "Reload to try again"):
            recorded = pages.every(events.read, task_id=task_id, event_type=",".join(reviews.SHOWN_EVENT_TYPES))
        return {"task_id": task_id, "rounds": reviews.shown(task, recorded)}

    @app.get(
        "/v1/performance",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Says how tasks did over the last days: how long they ran, what they cost and how often they merged.",
                (
                    "how are tasks performing",
                    "show the task performance",
                    "how fast do tasks finish",
                ),
                takes={"days": spoken.Input.number()},
            )
        ),
    )
    def performance_numbers(
        days: int = Query(30, ge=1, le=365),
        first: date | None = Query(default=None, alias="from"),
        last: date | None = Query(default=None, alias="to"),
        bucket: str = Query("day", pattern="^(day|week)$"),
        who: Caller = Depends(caller),
    ) -> dict:
        """What the work cost for the tasks whose last run finished in a range: from one day to another (UTC,
        both included), or with neither the last `days`. The cost per task, per pull request and per goal, the
        dollar-hours per successfully completed task and the tries to green, each as an average and a median,
        the first-try green rate, and the total, wasted, review-loop and planning spend (tasks/performance.py).
        `rates` says how fast each big figure moves per `bucket`, a day or a week, as its chart's trend does."""
        until = datetime.now(timezone.utc)
        since = until - timedelta(days=days)
        if first or last:
            end = last or until.date()
            start = first or end - timedelta(days=days - 1)
            if start > end or (end - start).days > 365:
                raise errors.YoursToFix("give a span of 1 to 366 days, with the start on or before the end")
            since = datetime.combine(start, datetime.min.time(), timezone.utc)
            until = datetime.combine(end + timedelta(days=1), datetime.min.time(), timezone.utc)
        with inbound.reading("the run events", "Reload to try again"):
            recorded = pages.every(events.read, event_type=",".join(performance.EVENT_TYPES))
        ids = sorted({e["task_id"] for e in recorded if e.get("task_id")})
        with app.state.pool.connection() as conn:
            # A console user's figures are of their own goals' tasks only.
            mine = store.seen(conn, ids)
            recorded = [e for e in recorded if e.get("task_id") in mine]
            goals, types = store.goals_of(conn, sorted(mine))
        numbers = performance.with_rates(recorded, goals, since, until, types, bucket)
        mine = numbers["dollar_hours_per_completed_task"]
        return {
            "since": since.isoformat(),
            "until": until.isoformat(),
            **numbers,
            # The date of the first record, so the page can say when a range starts before it.
            "first_record": performance.first_record(recorded),
            # Where that figure stands among measured harness and model pairs (tasks/leaderboard.py). The
            # average is the one their figures are: Σ(D × H) over Σ C.
            "leaderboard": leaderboard.board(mine["average"], numbers["tasks"]),
        }

    @app.get(
        "/v1/performance/series",
        openapi_extra=spoken.route(
            spoken.Unspoken("It feeds a chart of each figure over a range, which a spoken answer cannot show.")
        ),
    )
    def performance_series(
        first: date = Query(alias="from"),
        last: date = Query(alias="to"),
        bucket: str = Query("day", pattern="^(day|week)$"),
        who: Caller = Depends(caller),
    ) -> dict:
        """Each big Performance figure over a range, a day or a week at a time, for a chart: each bucket's
        average and median, the range's own, and a trend line (tasks/performance.py, series). The tasks are the
        same as GET /v1/performance takes for the range."""
        if first > last or (last - first).days > 365:
            raise errors.YoursToFix("give a span of 1 to 366 days, with the start on or before the end")
        since = datetime.combine(first, datetime.min.time(), timezone.utc)
        until = datetime.combine(last + timedelta(days=1), datetime.min.time(), timezone.utc)
        with inbound.reading("the run events", "Reload to try again"):
            recorded = pages.every(events.read, event_type=",".join(performance.EVENT_TYPES))
        ids = sorted({e["task_id"] for e in recorded if e.get("task_id")})
        with app.state.pool.connection() as conn:
            # A console user's figures are of their own goals' tasks only.
            mine = store.seen(conn, ids)
            recorded = [e for e in recorded if e.get("task_id") in mine]
            goals, types = store.goals_of(conn, sorted(mine))
        return performance.series(recorded, goals, since, until, types, bucket)

    @app.get(
        "/v1/reviewers",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Lists each reviewing model with the rounds it reviewed and how its findings held up.",
                (
                    "how are the reviewers doing",
                    "which reviewer finds the most",
                    "show the reviewers table",
                ),
                takes={"days": spoken.Input.number()},
            )
        ),
    )
    def reviewers_table(days: int = Query(30, ge=1, le=365), who: Caller = Depends(caller)) -> dict:
        """How each reviewer's findings turned out over the last `days`: rounds, findings, fixed, not fixed,
        dismissed and never judged, and what its review runs cost (tasks/reviewers.py). Read from the events, and
        counting only the tasks the asker reads with their cost (store.readable_figures)."""
        until = datetime.now(timezone.utc)
        since = until - timedelta(days=days)
        with inbound.reading("the review events", "Reload to try again"):
            recorded = pages.every(events.read, event_type=",".join(reviewers.EVENT_TYPES))
        with app.state.pool.connection() as conn:
            mine = store.readable_figures(conn, sorted({e["task_id"] for e in recorded if e.get("task_id")}))
        return {
            "since": since.isoformat(),
            "until": until.isoformat(),
            "reviewers": reviewers.table([e for e in recorded if e.get("task_id") in mine], since, until),
        }

    @app.get(
        "/v1/tasks/{task_id}/spend",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Says where the task's money went: each run's cost, and the total against the task's spend limit.",
                (
                    "what did the task cost",
                    "how much has the task spent",
                    "show the spend of the task",
                ),
                takes={"task_id": spoken.Input.task()},
            )
        ),
    )
    def task_spend(task_id: str, who: Caller = Depends(caller)) -> dict:
        """Where the task's money went: each of its runs with its kind, turns, tokens and cost, oldest first,
        and their totals against the task's spend limit. Only for whoever sees its goal's spend (store.get_spend)."""
        with app.state.pool.connection() as conn:
            task = visible(store.get_spend(conn, task_id), who)
        with inbound.reading("the task's events", "Reload to try again"):
            recorded = pages.every(events.read, task_id=task_id, event_type=",".join(spend.SPEND_EVENT_TYPES))
        rows = spend.runs(recorded)
        return {
            "task_id": task_id,
            "max_usd": task["max_usd"],
            "runs": rows,
            "totals": spend.totals(rows, spend.writing(recorded)),
        }

    @app.post(
        "/v1/tasks/{task_id}/clear",
        openapi_extra=spoken.route(
            spoken.Spoken(
                "Marks the task done if its pull request merged, and cancels it if not. The pull request stays on GitHub.",
                (
                    "clear the task",
                    "take the task off the list",
                    "clear this finished task",
                ),
                takes={"task_id": spoken.Input.task()},
            )
        ),
    )
    def clear(task_id: str, who: Caller = Depends(caller)) -> dict:
        """Take a ready or review_unresolved task off the list: closed when its pull request merged, as the
        merge's recorded event shows, else canceled. The pull request on GitHub is left as it is. Only a merge of
        the pull request it holds now counts: a reopened task's earlier one merged too (pulls.of_pull_request)."""
        with app.state.pool.connection() as conn:
            task = visible(store.get_to_change(conn, task_id), who)
        if task["status"] not in CLEARABLE:
            raise errors.NotNow(
                f"the task is {task['status']}, and only a task waiting at its pull request can be cleared. Reload the page"
            )
        number = (task.get("pr_url") or "").rstrip("/").rsplit("/", 1)[-1] or "?"
        try:
            recorded = pages.every(events.read, task_id=task_id, event_type="pull_request_merged")
            merged = bool(pulls.of_pull_request(recorded, task.get("pr_url") or ""))
        except Exception:  # noqa: BLE001 - an unreadable record clears as canceled, which the reason says
            merged = False
        if merged:
            status, reason = "closed", f"its pull request #{number} merged"
        else:
            status, reason = "canceled", f"cleared by {who.actor} with pull request #{number} not merged"
        with app.state.pool.connection() as conn, conn.transaction():
            ended = stops.Ended(stops.PERSON, person_asking(who))
            task, previous = store.set_status(conn, task_id, status, reason, ended=ended)
            added = [] if merged else approving.left(conn, task_id, who.actor)
        trust.tell(events, added)
        emit_status(task, previous, who.actor)
        return row(task)

    @app.post("/v1/tasks/{task_id}/recover")
    def recover(task_id: str, body: RecoverIn, who: Caller = Depends(service_only)) -> dict:
        """The supervisor's move for a running or admitted task that has no RunTask workflow behind it: back
        to the queue for a new workflow, canceled when it was asked to cancel, or failed once it has been
        recovered too often. 409 for a task in any other status."""
        with app.state.pool.connection() as conn:
            refreshing.require_start(conn, store.get(conn, task_id))
            task, previous = store.recover(conn, task_id, body.why, body.spent_usd)
        emit_status(task, previous, who.actor)
        events.emit(
            "task_recovered",
            {"from": previous, "to": task["status"], "recoveries": task["recoveries"], "why": body.why},
            task_id=task_id,
            actor=who.actor,
        )
        return task

    @app.post("/v1/tasks/{task_id}/stopped-by-switch")
    def stopped_by_switch(task_id: str, body: StoppedIn, who: Caller = Depends(service_only)) -> dict:
        """The scheduler's record that the kill switch stopped this try of the task. Answers whether the task
        is marked: one that has moved on, or that someone had asked to cancel, is not."""
        with app.state.pool.connection() as conn:
            return {"marked": store.mark_stopped_by_switch(conn, task_id, body.retries)}

    @app.post("/v1/tasks/{task_id}/drive", status_code=202)
    async def drive(task_id: str, body: DriveIn, who: Caller = Depends(service_only)) -> dict:
        """The supervisor's move for a ready or review_unresolved task it can move on: back to the queue for
        its pull request's merge, or through its review loop, with what it spent carried over. 409 for a task
        in any other status, one with no pull request, or one already sent back as often as allowed."""
        return await noted.started(events, lambda: driven(task_id, body, who))

    def driven(task_id: str, body: DriveIn, who: Caller) -> dict:
        with app.state.pool.connection() as conn:
            found = store.get(conn, task_id)
            refreshing.require_start(conn, found)
        seen = _seen(body.seen) or Seen.of(found)
        waits = refreshing.ahead(found, body.action, person=False)
        with app.state.pool.connection() as conn, conn.transaction():
            start = checked.check(conn, task_id, body.action, stops.MUXXY, seen)
            task, previous = store.drive(
                conn, start, body.why, body.spent_usd, body.counted, body.complexity, body.after_restart, waits
            )
            # A start over is new work, which nobody has read. Its author asked for none of it, so nothing counts as
            # withdrawn.
            over = body.action == "restart"
            ended = approving.ended_by(conn, task_id, who, "started it over") if over else ""
        approving.tell_ended(task_id, ended, who.actor)
        emit_status(task, previous, who.actor)
        sent = {"action": body.action, "why": body.why, "drives": task["drives"]}
        if task["resume"]:
            # The event takes no null, and one that starts from the base has nowhere to go on from.
            sent["resume"] = task["resume"]
        events.emit("task_driven", sent, task_id=task_id, actor=who.actor)
        return task

    @app.post("/v1/tasks/{task_id}/name")
    def set_name(task_id: str, body: NameIn, who: Caller = Depends(service_only)) -> dict:
        """Give a task its short name: the planner's, once it has written one."""
        with app.state.pool.connection() as conn:
            return store.set_name(conn, task_id, body.name)

    @app.post("/v1/tasks/{task_id}/waits_on")
    def set_waits_on(task_id: str, body: WaitsOnIn, who: Caller = Depends(service_only)) -> dict:
        """Record the issues a blocked or stopped task still waits for: the planner's sweep writes it."""
        with app.state.pool.connection() as conn, conn.transaction():
            before = store.hold(conn, task_id)
            task = store.set_waits_on(conn, task_id, body.refs)
            stop = stops.settle(conn, task_id) if before["waits_on"] != task["waits_on"] else None
        if stop is not None:
            tell_stop(task_id, stop, "waits", who.actor)
        return task

    @app.post("/v1/tasks/{task_id}/text")
    def take_text(task_id: str, body: TextIn, who: Caller = Depends(service_only)) -> dict:
        """Give a task that is not running its issue's text as it is now, for its next run (planner/refresh.py). 409 for
        one that moved since the planner read it, and for one that runs or has closed."""
        given = body.model_dump(exclude={"seen", "paths"})
        with app.state.pool.connection() as conn:
            text = store.IssueText(**given, paths=body.paths or [])
            task, stop = store.take_text(conn, task_id, Seen.of(body.seen.model_dump()), text)
        if stop is not None:
            tell_stop(task_id, stop, "new_words", who.actor)
        return task

    @app.post("/v1/tasks/{task_id}/pull_stands")
    def pull_stands(task_id: str, body: PullStandsIn, who: Caller = Depends(service_only)) -> dict:
        """Keep where a parked task's pull request stands, as the planner's sweep saw it. It tells nobody: only a later
        stop of the task reads it."""
        with app.state.pool.connection() as conn:
            pull = stops.Commits(body.pull_head, body.work_sha)
            return {"kept": store.pull_stands(conn, task_id, body.pr_url, pull)}

    @app.post(
        "/v1/tasks/{task_id}/pressed",
        openapi_extra=spoken.route(
            spoken.Unspoken("The console notes a step it just opened for a person. It is no request.")
        ),
    )
    def pressed(task_id: str, body: PressedIn, who: Caller = Depends(caller)) -> dict:
        """Note a step a person pressed that starts the task later, as the console opens the page it leads to. 409 for a
        task that is not stopped."""
        if person_asking(who) is None:
            raise inbound.NotAllowed(f"only a person can press a step, and {who.actor!r} is a service")
        with app.state.pool.connection() as conn:
            visible(store.get_to_change(conn, task_id), who)
            stop = stops.press(conn, task_id, body.step)
        tell_stop(task_id, stop, "pressed", who.actor)
        return {"stop": str(stop), "step": body.step}

    @app.post("/v1/tasks/{task_id}/splitting")
    def splitting(task_id: str, body: SplittingIn, who: Caller = Depends(service_only)) -> dict:
        """Start or end a split of the task's issue, for the planner, asked by someone who may change the task. A start
        answers with the attempt's id, and only an end that names it ends the split. 409 for a start while another split
        has not ended, however old it is, and for an end of a split that is not the one under way: neither changes
        anything."""
        if body.action == "end" and not body.splitting_id:
            raise errors.YoursToFix("say which split ended. Send the splitting_id its start answered with")
        attempt = body.splitting_id or ""
        with app.state.pool.connection() as conn:
            store.get_to_change(conn, task_id)
            if body.action == "start":
                stop, attempt = stops.start_split(conn, task_id)
            else:
                stop = stops.end_split(conn, task_id, attempt)
        tell_stop(task_id, stop, "splitting" if body.action == "start" else "split_ended", who.actor)
        return {"stop": str(stop), "splitting_id": attempt}

    @app.post(
        "/v1/stops/fixed",
        openapi_extra=spoken.route(
            spoken.Unspoken("A sysadmin marks an error fixed on the System health page, which lists the error's key.")
        ),
    )
    def fixed(body: FixedIn, who: Caller = Depends(caller)) -> dict:
        """A sysadmin says that what caused an error is fixed, for every task it stopped, whoever's they are. Answers
        with those tasks."""
        person = owners.asking()
        if person is None or not owners.asking_admin():
            raise inbound.NotAllowed("only a sysadmin can say that an error is fixed. Ask a sysadmin")
        everyones = Work.for_deployment("an error a sysadmin says is fixed")
        with everyones.run(), app.state.pool.connection() as conn:
            marked = stops.fix(conn, events.read, body.error_key)
        for stop, task_id in marked:
            tell_stop(task_id, stop, "fixed", who.actor)
        return {"tasks": sorted({task_id for _, task_id in marked})}

    @app.post("/v1/tasks/{task_id}/status")
    def set_status(task_id: str, body: StatusIn, who: Caller = Depends(service_only)) -> dict:
        settable = {"pr_url", "head_sha", "owner", "waiting_on", "reason_kind", "reason_facts", "waits_on"}
        fields = {k: v for k, v in body.model_dump().items() if k in settable and v is not None}
        with app.state.pool.connection() as conn:
            before = store.get(conn, task_id)
            if body.status == "running" and before["status"] == "queued":
                refreshing.require_start(conn, before, "running")
            elif body.status == "queued" and before["status"] != "queued":
                refreshing.require_start(conn, before)
            with conn.transaction():
                ended = stops.Ended(body.ended_by) if body.ended_by else None
                pull = stops.Commits(body.pull_head, body.work_sha) if body.pull_head and body.work_sha else None
                task, previous = store.set_status(
                    conn,
                    task_id,
                    body.status,
                    body.reason,
                    body.only_from,
                    ended,
                    pull,
                    _seen(body.seen),
                    health_impact=body.health_impact,
                    **fields,
                )
                task, waits = approving.parked(conn, task)
                # Its pull request was closed on GitHub, or its cancel ended its run.
                added = approving.left(conn, task_id, who.actor) if task["status"] == "canceled" else []
        trust.tell(events, added)
        emit_status(task, previous, who.actor)
        if waits is not None:
            events.emit("approval_waits", waits, task_id=task_id, actor=who.actor)
        if task["waiting_on"] == "budget" and before.get("waiting_on") != "budget":
            log.info("task %s is held for budget: %s", task_id, task["status_reason"])
            events.emit("budget_hold", {"reason": task["status_reason"] or ""}, task_id=task_id, actor=who.actor)
        # A review held before its fix run, or a round waiting for the verdict of the operator who took it over.
        if task["waiting_on"] in ("review", "operator_review") and before.get("waiting_on") != task["waiting_on"]:
            events.emit("review_hold", {"reason": task["status_reason"] or ""}, task_id=task_id, actor=who.actor)
        if task["waiting_on"] == "workflow_change" and before.get("waiting_on") != "workflow_change":
            reason = {"reason": task["status_reason"] or ""}
            events.emit("workflow_change_held", reason, task_id=task_id, actor=who.actor)
        if task["status"] == previous and before.get("waiting_on") not in (None, shown.FOR_SANDBOX):
            # No status moved and no new hold began, so nothing above says that the hold ended, or was written again.
            events.emit("task_wait_changed", {"waiting_on": task["waiting_on"] or ""}, task_id=task_id, actor=who.actor)
        waits_now = task["waiting_on"] == shown.FOR_SANDBOX
        if waits_now != (before.get("waiting_on") == shown.FOR_SANDBOX):
            events.emit("sandbox_wait", {"waiting": waits_now}, task_id=task_id, actor=who.actor)
        return task

    return app
