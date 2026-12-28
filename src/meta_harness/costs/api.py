"""The cost service's API and its harvest loop.

    GET  /v1/costs            costs over time: buckets, a series per value of a dimension, totals and the trend
    GET  /v1/costs/harnesses  the same work's cost on other coding harnesses (admins, compare.py)
    POST /v1/costs/harvest    harvest every source now (admins)
    POST /v1/costs/sizes      record a change of the VM's size from before the planner recorded it (admins)
    GET  /v1/costs/scale      each machine type's run slots and cost, how many servers the work needs and the ones added
                              and removed, for the Scale and cost page (everyone, scale.py)
    GET  /v1/costs/scale/now  what fills the servers now, for the same page (everyone, scale.py)
    GET  /v1/costs/scale/servers  each server and its task sandboxes in use, for the same page (everyone, scale.py)
    POST /v1/costs/scale/servers  add a server that holds only task sandboxes, remove one or keep one (admins,
                                  by_hand.py)

Each answer with days carries `marks`: the changes of the servers in them, for the charts' lines (machine.py).

A cost row is recorded by task, so the task's own facts that change after it spent, its issue's labels and
its pull request's outcome, are not on the row: the planner gives them when costs are asked for (the facts
callable), and a label or outcome filter is the tasks that have it. A task whose issue carries several labels
counts its cost under each in an even share in a breakdown by label, so the series still add up to the total.

Costs are gathered from their sources into one table (store.py) by a harvest every MH_COSTS_HARVEST_SECONDS:
what runs cost from the event service (model_source.py), what Muxxy's own model calls cost from the rows they leave
(call_source.py), and cloud cost from the billing export (cloud_source.py), the last at most once an hour after a read
that succeeded (CLOUD_READ_SECONDS). Each run's tokens and hours,
for the comparison, come from the event service too (run_usage.py), into tables of their own.
A source is a module with a harvest function, so another is added without changing the rest.

Every figure changes only when a harvest writes rows, so each answer is kept until the next harvest (`kept.py`), and
the tasks' labels and outcomes, slow to gather from the Task API and the event service, are gathered once a
harvest rather than on every request.

Who sees what is the access table's (access_levels.py), from the role the edge names, not the console's: a role that
reads COSTS, the sysadmin's, sees every source and every goal; anyone else sees only the model cost of their own work,
the tasks of the goals they created. The routes marked (admins) above are their areas' alone.

The routes are registered on the planner's app and the loop runs in its process, as the configuration API
does, until the cost service has a process of its own.
"""

from meta_harness import access_levels, kept
from meta_harness import owners
from meta_harness import errors
import asyncio
import logging
import threading
import time
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, date, datetime, timedelta
from typing import Any, Callable, Collection, Sequence, TypeVar

import psycopg
from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel

from meta_harness import db, fallback, spoken
from meta_harness.costs import (
    activity,
    added,
    by_hand,
    call_source,
    cloud_source,
    compare,
    gateway_source,
    machine,
    model_source,
    run_usage,
    scale,
)
from meta_harness.costs import series, store
from meta_harness.scheduler import servers
from meta_harness.work import Work
from meta_harness import environment
from meta_harness import user_keys
from meta_harness.planner import users

log = logging.getLogger("meta_harness.costs")
HARVEST_SETTING = "MH_COSTS_HARVEST_SECONDS"
DEFAULT_HARVEST_SECONDS = 300.0
MAX_DAYS = 400
# Where the sysadmin turns the billing export on, for the Health card's button (problems.FIX_AT).
BILLING_EXPORT_PAGE = "https://console.cloud.google.com/billing/export"
TOP_TASKS = 10
# Below this, what was spent in the span before is too little for a percentage change to mean anything: from
# a cent to $100 is not a "1,000,000% rise", it is new spending.
MIN_COMPARABLE_USD = 1.0
# The longest range the Hour view covers, and the longest the Day view draws at hourly points: past them a chart has
# too many points to read, and a day's points alone are smooth enough.
HOUR_VIEW_DAYS = 7
HOURLY_LINE_DAYS = 31
# The filters a request may give, each a comma-separated list of values.
FILTERS = ("source", "kind", "goal", "task", "repo", "model", "engine", "operator", "activity")
# The filters and breakdowns that are a task's facts, not a cost row's columns.
TASK_FACTS = ("label", "outcome")
# A task's pull request outcome: merged, closed without merging, still open, or none opened.
OUTCOMES = ("merged", "closed", "open", "none")
# A cloud read that fails the same way again is warned of at most this often; store.failed records every one.
REPEAT_WARNING_SECONDS = 3600.0
# The cloud source is read at most this often after a read that succeeded: each read queries the whole billing
# export for the last days, which BigQuery bills by bytes scanned, and the export changes a few times a day.
CLOUD_READ_SECONDS = 3600.0
# A billing export with no table yet is a setup step for the sysadmin, not a fault: said once a day. While it
# has none, each harvest fails the same way.
SETUP_WARNING_SECONDS = 86400.0


def _repeat_seconds(source: str, err: Exception) -> float:
    """How long the same failure of a source goes unsaid once it was warned of (store.failed keeps the pace, so a
    restart keeps it too): a cloud read, an hour; a billing export with no table yet, a day. Every other source's
    failure is warned of each time."""
    if source != cloud_source.SOURCE:
        return 0.0
    return SETUP_WARNING_SECONDS if isinstance(err, cloud_source.NoExportTable) else REPEAT_WARNING_SECONDS


def harvest_seconds() -> float:
    """How often the sources are harvested; 0 turns the loop off. A bad value falls back to the default, and
    says so (fallback.py)."""
    return fallback.seconds(HARVEST_SETTING, float(DEFAULT_HARVEST_SECONDS))


def check_settings() -> None:
    """At startup: a bad cost setting stops the service with its name."""
    harvest_seconds()
    compare.check_settings()
    try:
        cloud_source.check_settings()
    except cloud_source.BadSetting as err:
        raise RuntimeError(str(err)) from err


def harvest_all(
    events: Any,
    tasks: Any,
    goal: Callable[[str], dict | None],
    force: bool = False,
    settled: bool = False,
) -> dict[str, Any]:
    """Harvest every source once. A source that fails is recorded with why, and the others still run.

    The cloud source is skipped when its last harvest succeeded less than CLOUD_READ_SECONDS ago, unless force
    is set (an admin's harvest now). A failed read is tried again at the next pass.

    settled: whether this planner has run long enough to set when Muxxy's own calls begin to count from their rows
    (call_source.counted_from). Every source of this harvest counts by the one moment read here.

    The same cloud error is warned of again only REPEAT_WARNING_SECONDS later (SETUP_WARNING_SECONDS for a
    billing export with no table yet); a different one, or one after a read that succeeded, at once. The cost
    store keeps when each was warned of, so a deploy's restart does not say it again (store.failed).
    """
    found: dict[str, Any] = {}
    cache: dict[str, dict | None] = {}

    def task(task_id: str) -> dict | None:
        if task_id and task_id not in cache:
            try:
                cache[task_id] = tasks.get(task_id)
            except Exception:  # noqa: BLE001 - a task that is gone still cost what it cost
                cache[task_id] = None
        return cache.get(task_id)

    with db.session(autocommit=True) as conn:
        cost_log = environment.MH_GATEWAY_COST_LOG()
        since = call_source.counted_from(conn, settled)
        sources = [
            (model_source.SOURCE, lambda: model_source.harvest(conn, events, task, goal, since=since)),
            (model_source.HOURS, lambda: model_source.harvest(conn, events, task, goal, hourly=True, since=since)),
            (call_source.SOURCE, lambda: call_source.harvest(conn, since, task, goal)),
            (call_source.HOURS, lambda: call_source.harvest(conn, since, task, goal, hourly=True)),
            (gateway_source.SOURCE, lambda: gateway_source.harvest(conn, cost_log, people(conn), since=since)),
            (gateway_source.HOURS, lambda: gateway_source.harvest(conn, cost_log, people(conn), True, since)),
            (run_usage.SOURCE, lambda: run_usage.harvest(conn, events)),
        ]
        last_read = store.last_success(conn, cloud_source.SOURCE)
        if force or last_read is None or (datetime.now(UTC) - last_read).total_seconds() >= CLOUD_READ_SECONDS:
            sources.append((cloud_source.SOURCE, lambda: cloud_source.harvest(conn, datetime.now(UTC).date())))
        for source, run in sources:
            try:
                found[source] = run()
            except Exception as err:  # noqa: BLE001 - one source's failure is its own
                setup = isinstance(err, cloud_source.NoExportTable)
                warn = store.failed(conn, source, str(err), _repeat_seconds(source, err))
                if warn and setup:
                    # A billing export with no table yet is the sysadmin's to set up (docs/technical-design.md).
                    # Its own words, so it is its own problem: one line for both marks let a later failure of
                    # another kind unmark it.
                    log.warning(
                        "%s costs wait for their billing export: %s",
                        source,
                        err,
                        extra={"problem": "setup", "fix_at": BILLING_EXPORT_PAGE},
                    )
                elif warn:
                    # Most often the event service or BigQuery failing; a harvest of Muxxy's own rows rarely does.
                    log.warning("could not harvest %s costs: %s", source, err, extra={"problem": "outside"})
                else:
                    log.debug("could not harvest %s costs, again: %s", source, err)
                found[source] = f"failed: {err}"
    return found


def people(conn: Any) -> dict[str, str]:
    """Each user's email by the id the gateway records them by (user_keys.user_id), those whose access ended
    included: a call made for one still names them."""
    return user_keys.emails_by_id(user["email"] for user in users.list_users(conn))


def sources(conn: Any) -> dict[str, dict]:
    """Each cost source, for the page to say what it is showing and what it is not."""
    harvested = store.harvests(conn)
    configured = bool(environment.MH_BILLING_EXPORT_TABLE().strip())
    return {
        "model": {
            "configured": True,
            **harvested.get("model", {}),
            "note": "What model calls cost, from Muxxy's own records.",
        },
        "cloud": {
            "configured": configured,
            **harvested.get("cloud", {}),
            "note": "The Google Cloud bill, by service."
            if configured
            else f"Not connected: turn on the billing export to BigQuery and set {cloud_source.SETTING}.",
        },
        "temporal": {
            "configured": False,
            "note": "Temporal runs on the main server, so its cost is inside Compute Engine's, under cloud.",
        },
    }


def _matches(fact: dict, wanted: dict[str, list[str]]) -> bool:
    """Whether a task's facts meet every fact filter: one of the labels asked for, and one of the outcomes."""
    if "label" in wanted and not set(fact.get("labels") or []) & set(wanted["label"]):
        return False
    return "outcome" not in wanted or fact.get("outcome") in wanted["outcome"]


# A day, or an hour: rows of cost per day and per hour are mapped alike.
At = TypeVar("At", date, datetime)


def by_fact(rows: Sequence[tuple[At, str, Any]], facts: dict[str, dict], name: str) -> list[tuple[At, str, Any]]:
    """Each day's cost per task, (day, task id, cost), as each day's cost per label or outcome. A task with
    several labels puts an even share under each; a cost of no task, or of a task with none, is under ''."""
    found = []
    for day, task_id, usd in rows:
        fact = facts.get(task_id) or {}
        keys = (fact.get("labels") or [""]) if name == "label" else [fact.get("outcome") or ""]
        found.extend((day, key, usd / len(keys)) for key in keys)
    return found


# Whose a cost is when no person's email names it. A System health goal Muxxy starts is owned by `system`, and is
# the sysadmin's. Every other cost that names no person (a deploy's smoke task, planning or a writing pass of no
# goal) is Muxxy's own. A breakdown by user, the user filter and the users offered show these two in place of the
# names the costs were recorded under. A goal a sysadmin starts carries their email, and is theirs.
SYSADMIN = "sysadmin"
MUXXY = "muxxy"
PAYER_NAMES = {SYSADMIN: "Sysadmin", MUXXY: "Muxxy"}


def payer_of(operator: str) -> str:
    """Whose a cost recorded under this user is: the person's email, the sysadmin's, or Muxxy's own."""
    if "@" in operator:
        return operator
    return SYSADMIN if owners.is_system(operator) else MUXXY


def owner_names(conn: psycopg.Connection, goals: Collection[dict[str, Any]]) -> dict[str, str]:
    """Each goal's owner as a page names them, by the goal's id: the first name they signed in with, else their email. A
    goal no person owns is named as its costs name it, such as Sysadmin (payer_of)."""
    payers = {goal["id"]: payer_of(owners.owner_of(goal)) for goal in goals}
    people = [payer for payer in payers.values() if "@" in payer]
    names = {**PAYER_NAMES, **(users.first_names(conn, people) if people else {})}
    return {goal_id: names.get(payer) or payer for goal_id, payer in payers.items()}


def by_payer(rows: list[tuple[Any, str, Any]]) -> list[tuple[Any, str, Any]]:
    """Rows of cost per user, with the costs that name no person under the sysadmin or Muxxy."""
    return [(at, payer_of(key), usd) for at, key, usd in rows]


def recorded_as(picked: list[str], recorded: list[str]) -> list[str]:
    """The users the costs of the picked payers were recorded under: a person as themselves, the sysadmin and
    Muxxy as each name of theirs among the recorded ones, the empty one included."""
    return sorted({p for p in picked if "@" in p} | {u for u in ["", *recorded] if payer_of(u) in picked})


class Facts:
    """The tasks' facts the cost routes use: the copy from the last harvest, or gathered now when there is none
    yet."""

    def __init__(self, gather: Callable[[], dict[str, dict]]) -> None:
        self._gather = gather
        self._facts: dict[str, dict] | None = None
        self._lock = threading.Lock()

    def get(self) -> dict[str, dict]:
        """The tasks' facts. A failure to gather raises, as the gathering does."""
        with self._lock:
            found = self._facts
        if found is None:
            found = self._gather()
            with self._lock:
                self._facts = found
        return found

    def renew(self) -> None:
        """After a harvest: gather the facts again. When they cannot be gathered, the last copy stays until the
        next harvest."""
        try:
            found = self._gather()
        except Exception as err:  # noqa: BLE001 - the copy from before still serves, and the next request retries
            log.warning("could not read the tasks' labels and outcomes: %s", err, extra={"problem": "outside"})
            return
        with self._lock:
            self._facts = found


def _asked(name: str, **params: Any) -> tuple:
    """What an answer is kept under with its audience: the route and what was asked."""
    return (name, tuple(sorted((k, str(v)) for k, v in params.items())))


COSTS_SPOKEN = spoken.Spoken(
    "Tells what Muxxy cost over the last 30 days, split by source, with the trend and the most expensive tasks.",
    ("what did Muxxy cost", "show me the costs", "how much have I spent lately"),
)
GOAL_COSTS_SPOKEN = spoken.Spoken(
    "Tells what each goal cost over the last 30 days, most expensive first, split by kind of work.",
    ("what did each goal cost", "which goal cost the most", "show the cost of my goals"),
)
HARVEST_SPOKEN = spoken.Spoken(
    "Reads the latest costs from every source now, instead of waiting for the next scheduled read.",
    ("refresh the costs", "read the costs again now", "pull the latest cost numbers"),
)
SIZES_UNSPOKEN = spoken.Unspoken(
    "A size record needs two machine types and the task sandboxes each runs. It also needs the exact time from Google Cloud's audit log, which no one says."
)


class SizeChange(BaseModel):
    """A change of the VM's size an admin records: when it took effect, the size after and the size before."""

    changed_at: datetime
    machine_type: str
    slots: int | None = None
    from_machine_type: str
    from_slots: int | None = None


def _costs(conn: psycopg.Connection, size: machine.Size) -> float | None:
    """What the servers cost per month at a size (added.together). None when the price list cannot be read now, which is
    logged for System health: the change of size is recorded all the same, and says no cost."""
    try:
        return added.together(added.budget(), size.machine_type, servers.disk_gib(conn), size.machine_types)
    except psycopg.Error as err:
        log.warning(
            "the machine prices could not be read for a change of the VM's size: %s", err, extra={"problem": "work"}
        )
        return None


def _size_facts(conn: psycopg.Connection, size: machine.Size, before: machine.Size) -> machine.Facts:
    """The facts of a change of the main server's size (machine.py), which nobody asks for on Scale and cost: what the
    servers cost per month after and before it, from the price list as it is now."""
    return machine.Facts(usd_per_month=_costs(conn, size), from_usd_per_month=_costs(conn, before))


def record_size(events: Any) -> None:
    """Records the main server's size as the planner starts, when it differs from the last recorded (machine.py)."""
    with Work.for_deployment("the VM's size").run(), db.session(autocommit=True) as conn:
        machine.record(conn, events, datetime.now(UTC), facts=lambda size, before: _size_facts(conn, size, before))


def _everyones() -> bool:
    """Whether whoever is asking reads every user's costs and the cloud bill (access_levels.COSTS): a sysadmin, and
    an operator's key. Anyone else reads the model cost of their own work, as Performance shows it."""
    return owners.reads_area(access_levels.COSTS)


def _reading(everyones: bool) -> AbstractContextManager[Any]:
    """Every user's costs are every goal's, read as the deployment past each user's row rules (row_rules.py); a
    person's own are read as themselves."""
    return Work.for_deployment("an admin's costs of every goal").run() if everyones else nullcontext()


def _audience(everyones: bool, who: str) -> str:
    """Who may see a cost answer (kept.audience): one for whoever reads every user's costs, and anyone else's by
    their role."""
    return kept.audience(access_levels.ADMIN if everyones else owners.asking_role(), who)


def register(
    app: FastAPI,
    operator: Callable[..., str],
    events: Any,
    tasks: Any,
    goal: Callable[[str], dict | None],
    facts: Callable[[], dict[str, dict]] = dict,
) -> Callable[[], Any]:
    """Adds the cost routes. The access table holds who reaches each (access_levels.COSTS, SCALE and
    HARNESS_COMPARISON, through every service's app: auth.held_to_table), and the costs over time hold every user's
    costs to whoever reads COSTS. facts gives each task's issue labels and pull request outcome, {task id: {"labels":
    [...], "outcome": ...}}. Returns one turn of the harvest, for the service to repeat."""

    answers = kept.Answers()
    known_facts = Facts(facts)
    started = time.monotonic()
    compare.register(app, operator, lambda: bool(environment.MH_BILLING_EXPORT_TABLE().strip()))

    def delivered(first: date, last: date) -> int | None:
        """The tasks with costs from first to last whose pull request merged; None when the tasks' outcomes
        cannot be read."""
        try:
            known = known_facts.get()
        except Exception as err:  # noqa: BLE001 - without them the cost per task is left out, and the rest stands
            log.warning("could not read the tasks' outcomes: %s", err, extra={"problem": "outside"})
            return None
        with Work.for_deployment("an admin's model of the servers").run(), db.session(autocommit=True) as conn:
            in_view = store.tasks(conn, first, last, {})
        return sum(1 for task_id in in_view if (known.get(task_id) or {}).get("outcome") == "merged")

    scale.register(app, operator, delivered, tasks)
    by_hand.register(app, operator, events)

    def harvest_now(force: bool = False) -> dict[str, Any]:
        """Harvest every source as the deployment's own work, an admin's harvest too: it reads every task and
        goal a cost is of, and saves costs of other users' goals and of none, which an admin may not read."""
        settled = time.monotonic() - started >= call_source.SETTLED.total_seconds()
        with Work.for_deployment("the cost harvest").run():
            found = harvest_all(events, tasks, goal, force=force, settled=settled)
            known_facts.renew()
        answers.clear()
        return found

    async def harvest_turn() -> None:
        await asyncio.to_thread(harvest_now)

    @app.post("/v1/costs/harvest", openapi_extra=spoken.route(HARVEST_SPOKEN))
    def harvest(who: str = Depends(operator)) -> dict:
        return {"harvested": harvest_now(force=True)}

    @app.post("/v1/costs/sizes", openapi_extra=spoken.route(SIZES_UNSPOKEN))
    def add_size(body: SizeChange, who: str = Depends(operator)) -> dict:
        """Records a change of the VM's size that took effect before the planner recorded sizes, as Google
        Cloud's audit log shows it, so the cost charts draw its line. Returns the change as a chart's mark."""
        at = body.changed_at if body.changed_at.tzinfo else body.changed_at.replace(tzinfo=UTC)
        if at > datetime.now(UTC):
            raise errors.YoursToFix(
                "changed_at is in the future.",
                "Give the time the main server took its new size, from Google Cloud's audit log",
            )
        sizes = [
            machine.Size(body.machine_type.strip(), body.slots),
            machine.Size(body.from_machine_type.strip(), body.from_slots),
        ]
        if not all(machine.MACHINE_TYPE.fullmatch(size.machine_type) for size in sizes):
            raise errors.YoursToFix(
                "a machine type is a Compute Engine name, such as e2-highmem-16.", "Give the names the audit log shows"
            )
        if any(size.slots is not None and size.slots < 1 for size in sizes):
            raise errors.YoursToFix(
                "slots is a positive whole number.", "Give the number of task sandboxes each size could run"
            )
        with Work.for_deployment("an admin's record of the VM's size").run(), db.session(autocommit=True) as conn:
            recorded = machine.add(conn, events, sizes[0], at, sizes[1], who, _size_facts(conn, sizes[0], sizes[1]))
            found = machine.marks(conn, at.date(), at.date())
        answers.clear()
        return {"recorded": recorded, "marks": found}

    @app.get("/v1/costs/goals", openapi_extra=spoken.route(GOAL_COSTS_SPOKEN))
    def goal_costs(
        start: date | None = Query(default=None, alias="from"),
        end: date | None = Query(default=None, alias="to"),
        who: str = Depends(operator),
    ) -> dict:
        """What each goal's model cost is made of over the days, most expensive goal first: its task runs,
        reviews, fixes, planning, narratives and writing pass (`parts`, by kind) and their `total`. Whoever reads
        every user's costs sees every goal; anyone else, the goals their own work was for."""
        everyones = _everyones()
        last = end or datetime.now(UTC).date()
        first = start or last - timedelta(days=29)
        if first > last or (last - first).days > MAX_DAYS:
            raise errors.YoursToFix(f"give a span of 1 to {MAX_DAYS} days")
        return answers.answer(
            _asked("goals", first=first, last=last),
            _audience(everyones, who),
            lambda: (_goal_costs(first, last, who, everyones), True),
        )

    def _goal_costs(first: date, last: date, who: str, everyones: bool) -> dict:
        with _reading(everyones), db.session(autocommit=True) as conn:
            rows = store.by_goal(conn, first, last, None if everyones else who)
        found: dict[str, dict] = {}
        for goal_id, item, usd in rows:
            entry = found.setdefault(goal_id, {"goal_id": goal_id, "parts": {}, "total": 0.0})
            entry["parts"][item] = round(float(usd), 4)
            entry["total"] = round(entry["total"] + float(usd), 4)
        for entry in found.values():
            known = goal(entry["goal_id"]) or {}
            entry["title"] = known.get("title") or (known.get("statement") or entry["goal_id"])[:80]
            entry["status"] = known.get("status") or ""
        return {
            "from": first.isoformat(),
            "to": last.isoformat(),
            # In the order the work goes through them, from planning to what is posted and told at the end.
            "kinds": ["planning", "task", "review", "fix", "writing", "narratives"],
            "goals": sorted(found.values(), key=lambda g: -g["total"]),
        }

    @app.get("/v1/costs", openapi_extra=spoken.route(COSTS_SPOKEN))
    def costs(
        start: date | None = Query(default=None, alias="from"),
        end: date | None = Query(default=None, alias="to"),
        bucket: str = Query("day", pattern="^(hour|day|week|month)$"),
        group_by: str = Query(
            "source", pattern="^(source|kind|goal|task|repo|model|engine|operator|activity|label|outcome)$"
        ),
        source: str | None = None,
        kind: str | None = None,
        goal_id: str | None = Query(default=None, alias="goal"),
        task: str | None = None,
        repo: str | None = None,
        model: str | None = None,
        engine: str | None = None,
        activity_is: str | None = Query(default=None, alias="activity"),
        operator_is: str | None = Query(default=None, alias="operator"),
        label: str | None = None,
        outcome: str | None = None,
        who: str = Depends(operator),
    ) -> dict:
        """Costs from one day to another, in buckets, as one series per value of group_by, within the filters:
        the buckets, the series most expensive first, the totals, the change from the same number of days
        before (none when too little was spent then to compare), the linear trend, the most expensive tasks,
        and what each source is. Whoever reads every user's costs sees everything; anyone else, the
        model cost of their own work. label and outcome keep the costs of the tasks whose issue carries one
        of the labels, or whose pull request has one of the outcomes."""
        last = end or datetime.now(UTC).date()
        first = start or last - timedelta(days=29)
        if first > last or (last - first).days > MAX_DAYS:
            raise errors.YoursToFix(f"give a span of 1 to {MAX_DAYS} days")
        given = {
            "source": source,
            "kind": kind,
            "goal": goal_id,
            "task": task,
            "repo": repo,
            "model": model,
            "engine": engine,
            "operator": operator_is,
            "activity": activity_is,
        }
        filters = {name: [v for v in value.split(",") if v] for name, value in given.items() if value}
        everyones = _everyones()
        if not everyones:
            # Their own AI work, and nothing of the deployment's other costs.
            filters["source"] = ["model"]
            filters["operator"] = [who]
        wanted = {
            name: [v for v in value.split(",") if v]
            for name, value in (("label", label), ("outcome", outcome))
            if value
        }
        if unknown := set(wanted.get("outcome", [])) - set(OUTCOMES):
            raise errors.YoursToFix(f"outcome is one of {', '.join(OUTCOMES)}, not {unknown}")
        if bucket == "hour" and (
            filters.get("source") != [model_source.SOURCE] or (last - first).days >= HOUR_VIEW_DAYS
        ):
            raise errors.YoursToFix(
                f"the Hour view shows AI costs over {HOUR_VIEW_DAYS} days at most.",
                f"Pick AI and a range of {HOUR_VIEW_DAYS} days or fewer, or show the costs per day",
            )
        asked = _asked(
            "costs", first=first, last=last, bucket=bucket, group_by=group_by,
            filters=sorted((k, tuple(v)) for k, v in filters.items()), wanted=sorted((k, tuple(v)) for k, v in wanted.items()),
        )  # fmt: skip
        return answers.answer(
            asked,
            _audience(everyones, who),
            lambda: _costs(first, last, bucket, group_by, filters, wanted, everyones),
        )

    def _costs(
        first: date,
        last: date,
        bucket: str,
        group_by: str,
        filters: dict[str, list[str]],
        wanted: dict[str, list[str]],
        everyones: bool,
    ) -> tuple[dict, bool]:
        """The costs answer, and whether it may be kept: one built without the tasks' facts is not, so the next
        request tries them again."""
        needed = bool(wanted) or group_by in TASK_FACTS
        known: dict[str, dict] = {}
        gathered = True
        # Read for the cloud bill too, which has no task of its own, since its cost per delivered task counts the
        # tasks delivered in its days.
        try:
            known = known_facts.get()
        except Exception as err:  # noqa: BLE001 - without them only these filters, breakdowns and figures fail
            if needed:
                raise errors.OutsideError(
                    f"could not read the tasks: {str(err).rstrip('.')}.", "Try again in a minute."
                ) from err
            log.warning("could not read the tasks' labels and outcomes: %s", err, extra={"problem": "outside"})
            gathered = False
        if wanted:
            matching = {task_id for task_id, fact in known.items() if _matches(fact, wanted)}
            if "task" in filters:
                matching &= set(filters["task"])
            filters["task"] = sorted(matching)
        days = (last - first).days + 1
        # Only model costs have hours: the cloud bill has days alone.
        hours = filters.get("source") == [model_source.SOURCE]
        start = datetime.combine(first, datetime.min.time(), UTC)
        # The hours up to now's: an hour still to come has cost nothing yet, and would pull the line down.
        end = min(datetime.combine(last, datetime.min.time(), UTC) + timedelta(hours=23), datetime.now(UTC))
        end = end.replace(minute=0, second=0, microsecond=0)

        def by_hour(conn: Any, since: datetime, dimension: str, within: dict[str, list[str]]) -> list:
            if dimension in TASK_FACTS:
                return by_fact(store.by_hour(conn, since, end, "task", within), known, dimension)
            rows = store.by_hour(conn, since, end, dimension, within)
            return by_payer(rows) if dimension == "operator" else rows

        with _reading(everyones), db.session(autocommit=True) as conn:
            if everyones and "operator" in filters:
                filters["operator"] = recorded_as(filters["operator"], store.values(conn, "operator", {}))
            if bucket == "hour":
                built = series.build(by_hour(conn, start, group_by, filters), start, end, bucket)
            else:
                if group_by in TASK_FACTS:
                    rows = by_fact(store.by_day(conn, first, last, "task", filters), known, group_by)
                else:
                    rows = store.by_day(conn, first, last, group_by, filters)
                    rows = by_payer(rows) if group_by == "operator" else rows
                built = series.build(rows, first, last, bucket)
            # The Day view's line, at every hour: what the 24 hours up to it cost, through each day's own figure.
            hourly = (
                series.trailing(
                    by_hour(conn, start - timedelta(hours=23), group_by, filters),
                    start,
                    end,
                    [s["key"] for s in built["series"]],
                )
                if bucket == "day" and hours and days <= HOURLY_LINE_DAYS
                else None
            )
            total = float(store.total(conn, first, last, filters))
            before = float(store.total(conn, first - timedelta(days=days), first - timedelta(days=1), filters))
            costliest = store.top(conn, first, last, "task", filters, TOP_TASKS)
            choices = {
                name: store.values(conn, name, filters)
                for name in ("source", "kind", "goal", "repo", "model", "activity")
            }
            # The users whose work cost something, for an admin only: anyone else sees their own work alone.
            users = store.values(conn, "operator", filters) if everyones else []
            choices["operator"] = sorted({payer_of(u) for u in users})
            spent = [known[t] for t in store.values(conn, "task", filters) if t in known] if known else []
            # The cost source and kind leave the tasks counted alone: the cloud bill names no task, and a day's
            # cloud cost still went to the tasks delivered that day.
            task_filters = {k: v for k, v in filters.items() if k not in ("source", "kind")}
            in_view = store.tasks(conn, first, last, task_filters)
            if not known:
                task_days = []
            elif bucket == "hour":
                task_days = by_hour(conn, start, "task", task_filters)
            else:
                task_days = store.by_day(conn, first, last, "task", task_filters)
            pairs = store.active_users(conn, first, last, filters)
            described = sources(conn) if everyones else {"model": sources(conn)["model"]}
            marks = machine.marks(conn, first, last)
        # Within the source and operator in view, never narrowed by their own filter, as the others are.
        choices["label"] = sorted({name for fact in spent for name in fact.get("labels") or []})
        choices["outcome"] = [o for o in OUTCOMES if any(fact.get("outcome") == o for fact in spent)]
        merged = {task_id for task_id, fact in known.items() if fact.get("outcome") == "merged"}
        delivered = sum(1 for task_id in in_view if task_id in merged)
        by_bucket = (
            series.delivered_by_bucket(task_days, merged, start, end, bucket)
            if bucket == "hour"
            else series.delivered_by_bucket(task_days, merged, first, last, bucket)
        )
        active = [0] * len(built["totals"]) if bucket == "hour" else series.active_by_bucket(pairs, first, last, bucket)
        user_days = len(set(pairs))
        labels: dict[str, str] = {
            key: name
            for key, name in PAYER_NAMES.items()
            if key in choices["operator"] or (group_by == "operator" and key in {s["key"] for s in built["series"]})
        }
        labels.update(
            {
                key: name
                for key, name in activity.NAMES.items()
                if key in choices["activity"] or key in {s["key"] for s in built["series"]}
            }
        )
        for key in (
            {s["key"] for s in built["series"]} | set(choices["goal"]) if group_by == "goal" else set(choices["goal"])
        ):
            found = goal(key) if key.startswith("g-") else None
            if found:
                labels[key] = found.get("title") or found["statement"][:80]
        top_tasks = []
        for task_id, usd in costliest:
            # The title the facts carry, else the Task API's: a task the list leaves out is still asked for.
            title = (known.get(task_id) or {}).get("title")
            try:
                title = title or tasks.get(task_id).get("title")
            except Exception:  # noqa: BLE001 - a task that is gone is still named by its id
                title = None
            top_tasks.append({"task_id": task_id, "title": title, "usd": round(float(usd), 4)})
        trend = built["trend"]
        per_bucket = series.DAYS_IN[bucket]
        return {
            "from": first.isoformat(),
            "to": last.isoformat(),
            "bucket": bucket,
            "group_by": group_by,
            **built,
            "total": round(total, 4),
            "daily_average": round(total / days, 4),
            "previous_total": round(before, 4),
            "change_percent": round(100 * (total - before) / before, 1) if before >= MIN_COMPARABLE_USD else None,
            # A month at the rate the trend line ends on.
            "projected_month": round(max(trend["end"], 0) * 30 / per_bucket, 2) if trend else None,
            # The tasks with costs in view whose pull request merged, and the total divided among them: what a
            # delivered change cost, the work that failed or was given up on included. None when the tasks'
            # outcomes could not be read, or none merged.
            "delivered": delivered if known else None,
            "per_delivered": round(total / delivered, 2) if known and delivered else None,
            # The users with AI spend on a goal, from the operator filter alone: how many, their days added up, and
            # the total divided among those days. None when nobody was active.
            "active_users": len({user for _, user in pairs}),
            "user_days": user_days,
            "per_active_user": round(total / user_days, 2) if user_days else None,
            # How fast each figure above moves per bucket at the trend, positive when it rises (series.rates).
            "rates": series.rates(built["totals"], by_bucket, active, days, bucket),
            "top_tasks": top_tasks,
            "labels": labels,
            "choices": choices,
            "sources": described,
            "scope": "all" if everyones else "own",
            "marks": marks,
            # The Day view's line at hourly points, for AI costs over a month at most; none otherwise.
            "hourly": hourly,
        }, gathered

    return harvest_turn
