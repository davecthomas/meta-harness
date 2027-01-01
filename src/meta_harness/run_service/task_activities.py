"""The activities that tie a RunTask workflow to its task in the task service.

load_task reads the task from the Task API, set_task_status moves it, and the
record_* activities write the meta-harness run service's run and
routing_decision rows and append task_routed, attempt_finished and
pull_request_opened to the event service. They run only for a task submitted
through the Task API; a run started with a REF and task text skips them.

The Task API client and Postgres calls block, so each runs in a thread.

Environment: MH_TASKS_URL and MH_SERVICE_KEY (a key from the task service's
MH_SERVICE_KEYS), MH_DATABASE_URL, MH_EVENTS_URL.
"""

import asyncio
import dataclasses
import re
from decimal import Decimal
from typing import NamedTuple

from psycopg.types.json import Jsonb
from temporalio import activity
from temporalio.exceptions import ApplicationError

from meta_harness import code_hosts, db, outside, remote, said
from meta_harness.events import client as events_client
from meta_harness.run_service import events, goal_grants
from meta_harness.run_service.shared import (
    AttemptRecord,
    PublishedRecord,
    RouteRecord,
    StatusReceipt,
    TaskSpec,
    TaskStatusRequest,
)
from meta_harness.supervisor import failures
from meta_harness.tasks import kinds
from meta_harness.tasks.client import TaskApiError, TaskClient
from meta_harness import clients

# The version of attempt_finished a run's attempt is recorded under. v2 holds `paused`, a run its goal's pause
# stopped after its turn: v1 refused it, so the record failed, the task failed and the run's spend went uncounted.
ATTEMPT_FINISHED_VERSION = 2
# v3 adds `step_up`, a run still going at its turn checkpoint whose work a stronger model goes on from. Only that
# decision is recorded under v3 (attempt_version), so an event service still on code from before v3, as for a few
# seconds of a deploy, never meets it.
STEP_UP_VERSION = 3

# complexity on a task becomes the router's floor.
FLOOR_FOR_COMPLEXITY = {"high": "complex"}
# An issue sized small or medium (complexity low or medium) runs no higher than the router's default tier. The
# classifier reads a task's words, and sent 61% of tasks to the top tier, a small change to one setting among
# them (2026-11-29). The size is a second reading of the same issue, made for this. A task that fails there is
# run again on the stronger tier by the Task Manager (retry_stronger), which lifts this.
CAPPED_COMPLEXITY = ("low", "medium")


def _ceiling(task: dict) -> str:
    """The highest tier a task may be routed to: its own max_tier, else the default tier for a small or
    medium issue, else none."""
    if task["max_tier"]:
        return str(task["max_tier"])
    if (task["complexity"] or "") in CAPPED_COMPLEXITY:
        from meta_harness.run_service import routing

        try:
            return routing.default_tier()
        except Exception as err:  # noqa: BLE001 - a router that cannot be read caps nothing; routing reports it
            activity.logger.error(
                "the router's default tier could not be read, so the task has no ceiling: %s",
                err,
                extra={"problem": "setup", "fix_at": "config:tiers"},
            )
    return ""


def _floor(task: dict) -> str:
    """The lowest tier a task may be routed to: complexity high sets complex. A medium task without its own
    max_tier is floored at the router's default tier, so it never runs on a lower tier. A small task has none."""
    floor = FLOOR_FOR_COMPLEXITY.get(task["complexity"] or "", "")
    if floor or task["max_tier"] or task["complexity"] != "medium":
        return floor
    from meta_harness.run_service import routing

    try:
        return routing.default_tier()
    except Exception as err:  # noqa: BLE001 - a router that cannot be read floors nothing; routing reports it
        activity.logger.error(
            "the router's default tier could not be read, so the task has no floor: %s",
            err,
            extra={"problem": "setup", "fix_at": "config:tiers"},
        )
    return ""


GITHUB_REF = re.compile(r"^github:(?P<repo>[\w.-]+/[\w.-]+)#(?P<number>\d+)$")


def _tasks() -> TaskClient:
    return clients.tasks(strict=True)


def _task_api_error(err: TaskApiError) -> ApplicationError:
    # A refusal is the request's fault; anything else may pass on a retry.
    return ApplicationError(str(err), type="TaskApiError", non_retryable=err.status in (401, 403, 404, 409, 422))


class Limits(NamedTuple):
    """What the configuration says of a task's spend limit: the most one task may spend, the limit of a task with none of
    its own, and whether the budget policy only tracks what is spent."""

    ceiling: Decimal
    no_size: Decimal
    tracks: bool


def limits() -> Limits:
    from meta_harness.config import advanced
    from meta_harness.config import store as config_store

    # Read for every task, so a fallback the worker listed clears at the next task it loads after a fix.
    ceiling, no_size = config_store.task_spend_ceiling(), advanced.no_size_limit()
    return Limits(ceiling, no_size, config_store.budget_policy(fresh=True) == "track")


def limit_of(task: dict, said: Limits) -> str:
    """The task's spend limit as its workflow starts: its own, else Task spend limit with no size on the Advanced
    settings, and never more than the task policy's ceiling for one task. Under the budget policy `track` a task's
    own limit does not stop it, so it gets the ceiling: no task runs without a spend limit."""
    if said.tracks:
        return f"{said.ceiling:.2f}"
    if not task["max_usd"]:
        return f"{said.no_size:.2f}"
    own = Decimal(str(task["max_usd"]))
    return f"{min(own, said.ceiling):.2f}" if own > said.ceiling else str(task["max_usd"])


def _spend_limit(task: dict) -> str:
    return limit_of(task, limits())


def _less_carried(limit: str, task: dict) -> str:
    """The limit less what the task's runs had spent when the supervisor recovered it: a recovered task's new
    workflow starts counting from nothing, so the limit it is given is what the task has left. Never below
    nothing: a task with nothing left ends, or holds, before its first run."""
    from decimal import Decimal

    carried = Decimal(str(task.get("spent_carried_usd") or 0))
    if carried <= 0:
        return limit
    return f"{max(Decimal(limit) - carried, Decimal(0)):.2f}"


@activity.defn
async def load_task(task_id: str) -> TaskSpec:
    try:
        task = await asyncio.to_thread(lambda: _tasks().get(task_id))
    except TaskApiError as err:
        raise _task_api_error(err) from err
    match = GITHUB_REF.match(task["external_ref"])
    return TaskSpec(
        task_id=task["id"],
        status=task["status"],
        repo=task["repo"],
        title=task["title"],
        description=task["description"],
        checks=list(task["acceptance_checks"]),
        pin=task["pin"] or "",
        floor=_floor(task),
        ceiling=_ceiling(task),
        spend_limit_usd=_less_carried(_spend_limit(task), task),
        closes=f"{match['repo']}#{match['number']}" if match else "",
        goal_id=task.get("goal_id") or "",
        attempts=int(task.get("attempts") or 1),
        resume=task.get("resume") or "",
        resume_by=task.get("resume_by") or "",
        retries=int(task.get("retries") or 0),
        task_type=task.get("task_type") or "",
        task_kind=kinds.of(task),
        only_path=_only_path(task),
        external_ref=task.get("external_ref") or "",
        parent_task_id=task.get("parent_task_id") or "",
        reads=list(task.get("reads") or []),
        own_ceiling=str(task.get("max_tier") or ""),
    )


def _only_path(task: dict) -> str:
    """For a document's fix (kinds.DOCUMENT_FIX): its one path, the document's file, which its pull request may change
    alone and still be merged by Muxxy. "" for any other task, and for a fix with no one path, whose merge the kind
    holds for its owner all the same (document_fix.path_of)."""
    paths = list(task.get("paths") or [])
    return str(paths[0]) if kinds.of(task) == kinds.DOCUMENT_FIX and len(paths) == 1 else ""


# The kinds a run records when it says its pull request is ready for a person to merge (run_service/workflows.py
# _merge). How long the status waits for GitHub to say whether that pull request still needs a reviewer: the move to
# ready runs in an activity with a short limit, and a GitHub that is slow to answer must not fail it.
READY_TO_MERGE = ("ready_for_merge", "ready_no_goal")
REVIEW_READ_SECONDS = 5.0


def _opening(reason: str) -> str:
    """The sentences of a run's ready reason before the one that says the pull request is ready to merge."""
    kept = []
    for sentence in said.sentences(reason or ""):
        if "ready to merge" in sentence.lower():
            break
        kept.append(sentence)
    return " ".join(kept)


async def _as_github_stands(request: TaskStatusRequest) -> TaskStatusRequest:
    """A ready task's status as its pull request stands on GitHub: one that a reviewer must still approve, or that a
    reviewer asked changes of, is said so and never said to be ready to merge, unless the person who merges it may
    merge past the rule. A GitHub that does not answer within REVIEW_READ_SECONDS leaves it unread: the status says
    Muxxy asks again, and the Task Manager's next read of the pull request says which (supervisor/rules.py
    _review_holds). Only the run's sentence about the merge is replaced: what comes before it, and its facts, stay."""
    if request.status != "ready" or request.reason_kind not in READY_TO_MERGE or not request.pr_url:
        return request
    try:
        # A local repo's pull request is a file, with no reviewer to wait for.
        repo, number = code_hosts.pr_number(request.pr_url)
    except code_hosts.CodeHostError:
        return request
    need = None
    try:
        need = await asyncio.wait_for(code_hosts.of().review_needed(repo, number), REVIEW_READ_SECONDS)
    except (code_hosts.CodeHostError, TimeoutError) as err:
        activity.logger.info("set_task_status: could not read whether %s needs a review: %s", request.pr_url, err)
    if need is None or need.unread:
        # GitHub did not answer, or has not worked out yet whether its rules block the merge for the review it wants.
        kind, facts = failures.REVIEW_UNREAD, {**request.reason_facts, "number": number}
    else:
        # A person who may merge past the rule keeps Merge for a missing approval, never over a request for changes
        # (code_hosts.ReviewNeed.required, supervisor/rules.py _review_holds).
        if not need.required or (need.bypass and not need.changes):
            return request
        kind = failures.CHANGES_ASKED if need.changes else failures.REVIEW_WAIT
        facts = {
            **request.reason_facts,
            "number": number,
            **({"reviewers": list(need.reviewers)} if need.reviewers else {}),
            **({"code_owner": True} if need.code_owner else {}),
        }
    reason = " ".join(part for part in (_opening(request.reason), said.kind_text(kind, facts)) if part)
    return dataclasses.replace(request, reason=reason, reason_kind=kind, reason_facts=facts)


def _impact(request: TaskStatusRequest) -> dict | None:
    """Link only the operation that explains this stop, using the revision the workflow actually saw."""
    failure = request.health_failure
    if not failure or request.attempt is None or request.status_revision is None:
        return None
    cause = failures.blocking_cause(vars(request))
    if not cause or cause != failure.get("cause"):
        return None
    return {
        "failure_id": failure["failure_id"],
        "scoped_key": failure["scoped_key"],
        "cause": cause,
        "attempt": request.attempt,
        "revision": request.status_revision,
    }


def _write_status(request: TaskStatusRequest, fields: dict) -> StatusReceipt | str:
    """A lost reply can be recovered only from the exact block the write would have produced."""
    tasks = _tasks()
    link = _impact(request)
    if link:
        fields["health_impact"] = link
    try:
        task = tasks.set_status(request.task_id, request.status, request.reason or None, **fields)
    except TaskApiError as err:
        if err.status == 409 and link:
            expected = {**link, "task_id": request.task_id, "revision": link["revision"] + 1}
            rows = tasks.health_impact([request.task_id])
            if len(rows) == 1 and expected.items() <= rows[0].items():
                return StatusReceipt(expected["attempt"], expected["revision"])
        raise
    return StatusReceipt.for_write(task, request.attempt) or task["status"]


@activity.defn
async def set_task_status(request: TaskStatusRequest) -> StatusReceipt | str:
    """Move the task. Older workflows get the status name, newer ones the task owner's revision."""
    request = await _as_github_stands(request)
    fields: dict = {"pr_url": request.pr_url} if request.pr_url else {}
    if request.reason_kind:
        fields.update(reason_kind=request.reason_kind, reason_facts=request.reason_facts or {})
    if request.waiting_on is not None:
        fields["waiting_on"] = request.waiting_on
    if request.pull_head and request.work_sha:
        fields.update(pull_head=request.pull_head, work_sha=request.work_sha)
    try:
        return await asyncio.to_thread(_write_status, request, fields)
    except TaskApiError as err:
        raise _task_api_error(err) from err


def _insert_route(record: RouteRecord, labels: list[str]) -> None:
    route = record.route
    with db.session(autocommit=True) as conn, conn.transaction():
        conn.execute(
            "INSERT INTO run_service.routing_decision (task_id, route_no, route_tier, route_method, route_confidence, "
            "candidates, route_floor, route_ceiling, classifier_usd, config_id, classifier) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (task_id, route_no) DO NOTHING",
            (
                record.task_id,
                record.route_no,
                route.tier,
                route.method,
                route.confidence,
                Jsonb(labels),
                record.floor or None,
                record.ceiling or None,
                Decimal(route.classifier_usd),
                route.config_id,
                route.classifier,
            ),
        )


@activity.defn
async def record_route(record: RouteRecord) -> None:
    route = record.route
    labels = [c.label for c in route.candidates]
    await asyncio.to_thread(_insert_route, record, labels)
    events.emit(
        "task_routed",
        {
            "route_no": record.route_no,
            "tier": route.tier,
            "method": route.method,
            "confidence": route.confidence,
            "candidates": labels,
            "floor": record.floor or None,
            "ceiling": record.ceiling or None,
            "classifier_usd": route.classifier_usd,
            # Which classifier picked the tier, "engine:model". The schema takes fields beyond its own.
            "classifier": route.classifier,
        },
        task_id=record.task_id,
        # One event per route call, however often Temporal retries this activity.
        event_id=events.stable_id(record.task_id, "task_routed", record.route_no),
    )


def _insert_run(record: AttemptRecord) -> None:
    a, h = record.attempt, record.harness
    with db.session(autocommit=True) as conn, conn.transaction():
        # When the run worked, what it started from, what it was allowed and the turns it finished, kept beside its cost
        # as it started and as it stopped (activities._keep_start and _keep_end).
        kept = conn.execute(
            "SELECT started_at, stopped_at, base_sha, limits, turns, earlier_turns "
            "FROM run_service.run_cost WHERE run_id = %s",
            (a.run_id,),
        ).fetchone()
        started, stopped, base, limits, turns, earlier = kept or (None,) * 6
        # A run taken up again on a new harness server counts from none there, and its result says only those turns.
        goes = [count for count in (h.turns if h else turns, earlier) if count is not None]
        conn.execute(
            "INSERT INTO run_service.run (id, task_id, attempt_no, route_tier, candidate, harness_profile, model, "
            "decision, detail, status, end_reason, turns, tokens_in, tokens_out, spent_usd, files_changed, pr_review, "
            "started_at, stopped_at, base_sha, limits, ended_on) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (id) DO NOTHING",
            (
                a.run_id,
                record.task_id,
                a.attempt,
                a.tier,
                a.candidate,
                record.candidate.profile_name,
                f"{record.candidate.engine}:{record.candidate.model}",
                a.decision,
                a.detail,
                h.status if h else None,
                h.end_reason if h else None,
                sum(goes) if goes else None,
                h.tokens_in if h else None,
                h.tokens_out if h else None,
                Decimal(a.spent_usd),
                Jsonb(h.files_changed if h else []),
                a.pr_review,
                started,
                stopped,
                base,
                Jsonb(limits) if limits is not None else None,
                record.ended_on or None,
            ),
        )


def attempt_version(decision: str) -> int:
    """The version of attempt_finished a run's attempt with this decision is recorded under."""
    return STEP_UP_VERSION if decision == "step_up" else ATTEMPT_FINISHED_VERSION


def attempt_finished(record: AttemptRecord) -> dict:
    """The attempt_finished payload for one run: how it ended and what it spent. A goal's spend is summed from
    these, and the event service checks each against the version of the type's schema attempt_version names."""
    a, h = record.attempt, record.harness
    return {
        "attempt": a.attempt,
        "tier": a.tier,
        "candidate": a.candidate,
        "decision": a.decision,
        "detail": a.detail,
        "spent_usd": a.spent_usd,
        "status": h.status if h else None,
        "end_reason": h.end_reason if h else None,
    }


@activity.defn
async def record_attempt(record: AttemptRecord) -> None:
    a = record.attempt
    await asyncio.to_thread(_insert_run, record)
    # Appended now, not queued: a goal's spend is summed from these events, so one lost with a worker would be
    # money no limit counts. A failure fails the activity, which Temporal retries; the stable id keeps one event.
    try:
        await asyncio.to_thread(
            events.append,
            "attempt_finished",
            attempt_finished(record),
            schema_version=attempt_version(a.decision),
            task_id=record.task_id,
            run_id=a.run_id,
            event_id=events.stable_id(a.run_id, "attempt_finished"),
        )
    except remote.Refused as err:
        if not events_client.may_pass(err):
            raise
        # An outage longer than the call's own tries. Left as it is, Temporal would not try it again (errors_interceptor).
        raise ApplicationError(str(err), type="EventsUnavailable") from err
    # Only once the event is stored is the spend counted as spent, so the goal holds its grant back till then.
    goal_id = await asyncio.to_thread(goal_grants.release, record.task_id)
    if goal_id:
        # It wakes the scheduler, which may now start a task that waited for the goal's budget.
        events.emit("goal_grant_returned", {"goal_id": goal_id})
    # Last, so a retry of this activity after a failure above counts the run once.
    await observe_models(record)


# The systems a run's model calls go through. They happen inside the run's sandbox, out of the control plane's sight.
MODEL_SYSTEMS = ("model_gateway", "model_provider")


async def observe_models(record: AttemptRecord) -> None:
    """What a run's record shows of the model gateway and the model provider (outside.py), the only place the
    control plane sees them. A run that ended on their failure counts as a give-up of the system its error names,
    so enough of them put it down: the scheduler starts no run into it, and a task it failed waits for it and runs
    once more when it is back. A run whose model answered counts as both systems answering, whether or not this
    worker saw them give up (outside.answered): one that restarted during the outage did not. A call the gateway
    refused for good names no system (outside.classify), so one task's own bad request puts nothing down."""
    harness = record.harness
    if harness is None:
        return
    if harness.end_reason in failures.PROVIDER_END_REASONS:
        system = outside.classify(f"({harness.end_reason}): {harness.error or ''}")
        if system is not None and system.id in MODEL_SYSTEMS:
            outside.gave_up(system, harness.error or harness.end_reason)
        return
    if harness.tokens_out > 0:
        await outside.answered(*MODEL_SYSTEMS)


@activity.defn
async def record_published(record: PublishedRecord) -> StatusReceipt | None:
    """Saves the pull request on the task as soon as it opens, and records pull_request_opened.

    The task stays running through its review loop, so without this its record would show no pull
    request until the task ended, and the console could not list it.
    """
    p = record.published
    try:
        task = await asyncio.to_thread(
            lambda: _tasks().set_status(
                record.task_id,
                "running",
                "its pull request is open, waiting for its checks",
                pr_url=p.pr_url,
                head_sha=p.commit,
            )
        )
    except TaskApiError as err:
        raise _task_api_error(err) from err
    events.emit(
        "pull_request_opened",
        {
            "pr_url": p.pr_url,
            "branch": p.branch,
            "files": p.files,
            # What the description says it came from, for the task's page; none from a resumed pull request.
            **({"provenance": p.provenance} if p.provenance else {}),
        },
        task_id=record.task_id,
        event_id=events.stable_id(record.task_id, "pull_request_opened", p.commit),
    )
    return StatusReceipt.for_write(task, record.attempt)
