"""Model cost, harvested from the events that record it.

A run's cost is its `attempt_finished` event: what the run's grant counted, the figure every other total in
the meta-harness uses. The router's classifier is `task_routed`. Each harvest reads the events after the position the
last one reached, and saves their costs with the new position in one transaction, so an event is counted once however
a harvest ends.

Muxxy's own model calls count from their rows (call_source.py). The other events here, such as `issue_sized`, each hold
what one of those calls cost, and count for a call saved before `call_source.counted_from` alone. They can go, with
`_before_the_rows`, once every event from before the hour after that moment is counted.

The same events fill the hourly table under a harvest of their own, HOURS, with its own position: it began at the
first event, so the hours of every cost counted before the table existed are there too.
"""

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Callable

import psycopg

from meta_harness import goal_repos, local_repos, spend
from meta_harness.costs import activity, store
from meta_harness.costs.store import Cost

SOURCE = "model"
# The harvest of the same events into the hourly table: its own position and counted events, the same costs.
HOURS = "model_hours"
# The event that holds what a run cost.
RUN_ENDED = "attempt_finished"
EVENT_TYPES = (
    f"{RUN_ENDED},goal_drafted,goal_titled,goal_update_written,issue_sized,plan_fixes_assessed,"
    "failure_diagnosed,split_drafted,task_names_written,writing_checked,overview_report_written,"
    "overview_question_answered,issue_fix_drafted,next_steps_written,narrative_written"
)
# What a goal's narrative, or its next steps, cost: telling the operator about the work, apart from planning it.
NARRATIVES = "narratives"
NARRATIVE_EVENTS = ("narrative_written", "next_steps_written")
# The events whose own writing pass rides on them, as `writing`.
CARRIES_WRITING = ("goal_update_written", "overview_report_written", "overview_question_answered")
# The router's classifier call, on `task_routed`. It is read by harvests of its own, ROUTES and ROUTE_HOURS, that began
# at the first event, so the classifier costs from before the event was counted are there too.
ROUTED = "task_routed"
# The two costs that leave no call row. User activity needs their exact times before the harvest groups them.
TASK_COSTS = {RUN_ENDED: "spent_usd", ROUTED: "classifier_usd"}
ROUTES = "model_routes"
ROUTE_HOURS = "model_route_hours"
PAGE = 2000
# How long after its call an event can come and still be matched with the call's row (`_before_the_rows`).
LATE = timedelta(hours=1)
# The kind of cost a writing pass's rewrite is.
WRITING = "writing"


def task_cost(event: dict) -> Decimal:
    """What a run or its routing cost, as recorded on the task."""
    return Decimal(str((event.get("payload") or {}).get(TASK_COSTS[event["event_type"]]) or 0))


def model_of(candidate: str) -> tuple[str, str]:
    """The engine and model of a candidate, `harness:<profile>/<engine>:<model>`, or of `<engine>:<model>`."""
    engine, _, model = candidate.rpartition("/")[2].partition(":")
    return (engine, model) if model else ("", engine)


def code_host_repo(repo: str | None) -> str:
    """The task's repo as a cost names it: owner/name on a code host, or none for a path on the deployment's own
    machine (the deploy's smoke task's bare repo), which is no repo a person works in."""
    return "" if not repo or local_repos.is_local(repo) else repo


def kind_of(task: dict | None, tier: str | None) -> str:
    """What kind of run the money went to: a review, a fix, planning, or a task's own run."""
    if tier in ("review", "fix"):
        return tier
    return "planning" if (task or {}).get("task_type") == "plan" else "task"


def kind_of_event(event_type: str) -> str:
    """What kind of cost a single model call is, by the event that records it."""
    if event_type == "writing_checked":
        return WRITING
    return NARRATIVES if event_type in NARRATIVE_EVENTS else "planning"


def _at(event: dict) -> datetime:
    return datetime.fromisoformat(str(event["time_utc"]).replace("Z", "+00:00"))


def _day(event: dict) -> date:
    return _at(event).date()


def _before_the_rows(conn: psycopg.Connection, event: dict, usd: Decimal, since: datetime | None) -> bool:
    """Whether a call whose cost an event holds was saved before the rows count (`since`), so it counts here. An event
    comes after its call, so one from before then is of a call from before then. For an event from the hour after, the
    call's row says: the newest one saved before the event for that type of event and that cost."""
    at = _at(event)
    if since is None or at < since:
        return True
    if at >= since + LATE:
        return False
    called = spend.saved_at(conn, event["event_type"], usd, at - LATE, at)
    return called is not None and called < since


def harvest(
    conn: psycopg.Connection,
    events: Any,
    task: Callable[[str], dict | None],
    goal: Callable[[str], dict | None],
    hourly: bool = False,
    since: datetime | None = None,
) -> int:
    """Harvest every model cost recorded since the last harvest. task and goal read one by id, or None when
    it is gone. hourly: into the hourly table, as the HOURS harvest. since: when Muxxy's own calls began to count from
    their rows (call_source.counted_from), None before they have. Returns how many new events were read, those of the
    router's classifier calls included."""
    name, routes = (HOURS, ROUTE_HOURS) if hourly else (SOURCE, ROUTES)
    counted = 0
    for source, types in ((name, EVENT_TYPES), (routes, ROUTED)):
        with conn.transaction():
            store.lock(conn, source)
            counted += _harvest(conn, events, task, goal, source, types, hourly, since)
    return counted


def _harvest(
    conn: psycopg.Connection,
    events: Any,
    task: Callable[[str], dict | None],
    goal: Callable[[str], dict | None],
    name: str,
    types: str,
    hourly: bool,
    since: datetime | None,
) -> int:
    counted = 0
    # The position is read under the source's lock, in the transaction that adds. Reading starts a margin
    # below it, and an event already counted is skipped, so one that committed late is counted once.
    position = store.position(conn, name)
    # A position stored before any event was marked counted has no marks to dedupe against: its events up to
    # the position were counted already, so reading starts at it.
    if store.has_counted(conn, name):
        position = max(0, position - store.MARGIN)
    while True:
        page = events.read(from_position=position, limit=PAGE, event_type=types)
        seen = page["events"]
        if not seen:
            return counted
        ids = {id(e): str(e.get("event_id") or f"position:{e['position']}") for e in seen}
        fresh = store.claim(conn, name, [(ids[id(e)], int(e["position"])) for e in seen])
        found = [e for e in seen if ids[id(e)] in fresh and e["event_type"] in types.split(",")]
        costs = []
        for event in found:
            payload = event.get("payload") or {}
            if event["event_type"] == RUN_ENDED:
                usd = task_cost(event)
                spec = task(event.get("task_id") or "") or {}
                owner = goal(spec.get("goal_id") or "") or {}
                engine, model = model_of(str(payload.get("candidate") or ""))
                cost = Cost(
                    day=_day(event),
                    at=_at(event),
                    source=SOURCE,
                    item=kind_of(spec, payload.get("tier")),
                    activity=activity.of_run(spec, payload.get("tier")),
                    usd=usd,
                    goal_id=spec.get("goal_id") or "",
                    task_id=event.get("task_id") or "",
                    repo=code_host_repo(spec.get("repo")),
                    model=model,
                    engine=engine,
                    # Who the work was for: the operator who created the goal, else whoever submitted the task.
                    operator=owner.get("created_by") or spec.get("caller") or "",
                )
            elif event["event_type"] == ROUTED:
                usd = task_cost(event)
                spec = task(event.get("task_id") or "") or {}
                owner = goal(spec.get("goal_id") or "") or {}
                engine, model = model_of(str(payload.get("classifier") or ""))
                cost = Cost(
                    day=_day(event),
                    at=_at(event),
                    source=SOURCE,
                    item=kind_of(spec, None),
                    activity=activity.CLASSIFY,
                    usd=usd,
                    goal_id=spec.get("goal_id") or "",
                    task_id=event.get("task_id") or "",
                    repo=code_host_repo(spec.get("repo")),
                    model=model,
                    engine=engine,
                    operator=owner.get("created_by") or spec.get("caller") or "",
                )
            elif event["event_type"] == "writing_checked" and event.get("task_id"):
                usd = Decimal(str(payload.get("usd_cost") or 0))
                spec = task(event["task_id"]) or {}
                owner = goal(spec.get("goal_id") or "") or {}
                engine, model = model_of(str(payload.get("model") or ""))
                cost = Cost(
                    day=_day(event),
                    at=_at(event),
                    source=SOURCE,
                    item=WRITING,
                    activity=activity.OF_EVENT["writing_checked"],
                    usd=usd,
                    goal_id=spec.get("goal_id") or "",
                    task_id=event["task_id"],
                    repo=code_host_repo(spec.get("repo")),
                    model=model,
                    engine=engine,
                    operator=owner.get("created_by") or spec.get("caller") or "",
                )
            else:
                usd = Decimal(str(payload.get("usd_cost") or 0))
                engine, model = model_of(str(payload.get("model") or ""))
                # A narrative names what it is about as its scope: a goal's id, or the Overview's, which is no goal's.
                scope = str(payload.get("scope") or "")
                about = payload.get("goal_id") or (scope if scope.startswith("g-") else "")
                owner = goal(about) or {}
                cost = Cost(
                    day=_day(event),
                    at=_at(event),
                    source=SOURCE,
                    item=kind_of_event(event["event_type"]),
                    activity=activity.OF_EVENT.get(event["event_type"], ""),
                    usd=usd,
                    goal_id=about,
                    repo=goal_repos.item_repo(owner.get("repos") or []),
                    model=model,
                    engine=engine,
                    operator=owner.get("created_by") or event.get("actor") or "",
                )
            leaves_no_row = event["event_type"] in TASK_COSTS
            if usd and (leaves_no_row or _before_the_rows(conn, event, usd, since)):
                costs.append(cost)
            # An update's or a report's own writing pass rides on its event: the rewrite's cost is a writing cost,
            # of the update's goal.
            passed = payload.get("writing") if event["event_type"] in CARRIES_WRITING else None
            rewrite_usd = Decimal(str(passed.get("usd_cost") or 0)) if isinstance(passed, dict) else Decimal(0)
            if passed and rewrite_usd and _before_the_rows(conn, event, rewrite_usd, since):
                engine, model = model_of(str(passed.get("model") or ""))
                costs.append(
                    replace(
                        cost,
                        item=WRITING,
                        activity=activity.OF_EVENT["writing_checked"],
                        usd=rewrite_usd,
                        model=model,
                        engine=engine,
                    )
                )
        position = max(int(event["position"]) for event in seen)
        store.add(conn, name, costs, position, hourly=hourly)
        counted += len(found)
        if len(seen) < PAGE:
            return counted
