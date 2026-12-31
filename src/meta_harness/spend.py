"""Whether a model call may be made, and what it cost (AGENTS.md).

Every model call Muxxy's services make passes here twice (meta_harness/ai.py): `allow` before it is sent and
`record` after. A limit is a rule registered once. `allow` asks each rule that covers the call's purpose, and the
first that is reached refuses the call with what to raise and where. No feature holds a limit of its own.

A run's calls are held by its grant at the gateway, and a task's and a goal's budgets by the run service. Those are
not here. The Costs page counts Muxxy's own model calls from the rows `record` leaves (costs/call_source.py).
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import psycopg

from meta_harness import db, display, errors
from meta_harness.call_provenance import CallProvenance, identifier
from meta_harness.tasks import rows as task_rows
from meta_harness.work import Work

log = logging.getLogger("meta_harness.spend")

# The most every direct model call together may cost in a day, whoever pays: Cap on Muxxy's model calls in 24 hours,
# on the Advanced settings (config/advanced.py), whose default is MH_MODEL_CALLS_DAY_USD, else $100. A hard cap: Muxxy
# runs no model with no limit over it. A bad value falls back to the default, which is the safe side.
DAY_SETTING = "MH_MODEL_CALLS_DAY_USD"


class OverLimit(errors.SettingError):
    """A spend limit is reached, so the call was not made."""

    def __init__(self, limit: Limit, spent: Decimal, most: Decimal) -> None:
        self.limit, self.spent, self.most = limit, spent, most
        # Where the limit is raised, as the limit says: Muxxy Health's button and the console's link to the field.
        self.fix_at, self.fix_field = limit.fix_at, limit.fix_field
        super().__init__(
            f"The spend limit on {limit.says} is reached: {display.money(spent)} of {display.money(most)} "
            f"{limit.window_says}, so Muxxy called no model.",
            limit.raise_it,
        )


@dataclass(frozen=True)
class Limit:
    """One spend limit: the purposes it covers, the window it sums, and where its amount comes from."""

    name: str
    # What a person calls the thing that is limited, and the window, in a sentence.
    says: str
    window_says: str
    # How to raise it: the last sentence of a refusal.
    raise_it: str
    # The purposes it covers: each purpose starting with one of these. Empty: every purpose.
    purposes: tuple[str, ...]
    # When the window that holds `now` began.
    since: Callable[[datetime], datetime]
    # The most the window may spend, read when it is asked. None: no limit is set, and the rule passes.
    most: Callable[[], Decimal | None]
    # What was spent in the window before this ledger held it: a feature's old table, until its window passes.
    before: Callable[[datetime], Decimal] | None = None
    # Where a sysadmin raises it (problems.FIX_AT), such as `config:advanced`, and its Advanced setting's key, which
    # the console links for a sysadmin. A reached limit names its kind's page alone: a dotted `config:<kind>.<key>`
    # is a setting that fell back to its default, which System health calls fixed once it leaves that list.
    fix_at: str | None = None
    fix_field: str | None = None
    # A personal budget counts only this payer's calls. Shared caps still count every payer.
    per_payer: bool = False

    def covers(self, purpose: str) -> bool:
        return not self.purposes or any(purpose.startswith(p) for p in self.purposes)

    def total(self, work: Work, now: datetime) -> Decimal:
        """What counts against this limit now, for both the check and the balance shown to its payer."""
        since = self.since(now)
        if self.per_payer:
            if not work.payer:
                raise errors.Fault("A personal spend limit needs a payer.")
            return spent(self.purposes, since, payer=work.payer)
        return spent(self.purposes, since) + (self.before(since) if self.before else Decimal(0))


def day(now: datetime) -> datetime:
    """The start of the UTC day."""
    return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def month(now: datetime) -> datetime:
    """The start of the UTC month."""
    return day(now).replace(day=1)


def last_day(now: datetime) -> datetime:
    """A day ago."""
    return now - timedelta(days=1)


_limits: dict[str, Limit] = {}


def limit(rule: Limit) -> Limit:
    """Registers a limit, once, by name. Registering the same name again replaces it."""
    _limits[rule.name] = rule
    return rule


def limits() -> list[Limit]:
    """Every registered limit."""
    return list(_limits.values())


def amount(value: Any) -> Decimal:
    """A cost as a Decimal, 0 for none or for what is not an amount."""
    try:
        found = Decimal(str(value or "0"))
    except InvalidOperation:
        return Decimal(0)
    return found if found.is_finite() and found > 0 else Decimal(0)


# What became of a try of a model call: the gateway answered it, it answered with an error, or it gave no answer.
ANSWERED, FAILED, LOST = "answered", "failed", "lost"


@dataclass(frozen=True)
class Try:
    """One try of a model call that was sent, as its row keeps it: what it cost, who paid, which call it was and what
    it was about. It holds no prompt, no answer, no error's text and no name (call_provenance.py)."""

    purpose: str
    payer: str | None
    # The model that was asked, as engine:model.
    model: str
    usd: Decimal
    # The prompts it used (prompts.Prompt.used).
    prompts: tuple[str, ...] = ()
    status: str = ANSWERED
    call: CallProvenance = CallProvenance()
    # The Muxxy event its cost is recorded on (recorded_on), and the goal and the task the work was about. "" for none.
    event: str = ""
    goal_id: str = ""
    task_id: str = ""
    # The repo the work was about, as owner/name. "" for none, or several.
    repo: str = ""


@dataclass(frozen=True)
class Saved:
    """A try as its row holds it."""

    id: int
    # When the call ended.
    at: datetime
    tried: Try


class Ledger:
    """Where each call's cost is kept: the planner's database.

    A limit counts every payer's calls, whoever's work asks. The row rules hide another user's goal from a user's
    work (row_rules.py), so under that work the sum would leave calls out and let one through that a limit stops. So
    the ledger reads and writes as the deployment, whatever work is in effect."""

    _WORK = Work.for_deployment("the spend limits")

    def spent(self, purposes: tuple[str, ...], since: datetime, *, payer: str | None = None) -> Decimal:
        where = "at >= %s"
        values: list[datetime | str] = [since]
        if payer is not None:
            where += " AND payer = %s"
            values.append(payer)
        if purposes:
            where += " AND (" + " OR ".join("purpose LIKE %s" for _ in purposes) + ")"
            values += [p.replace("%", r"\%").replace("_", r"\_") + "%" for p in purposes]
        with db.session(self._WORK, autocommit=True) as conn:
            row = conn.execute(
                f"SELECT COALESCE(sum(usd), 0) FROM planner.model_spend WHERE {where}", values
            ).fetchone()
        return Decimal(str(row[0] if row else 0))

    def add(self, tried: Try) -> None:
        call = tried.call
        row = {
            "purpose": tried.purpose,
            "payer": tried.payer,
            "model": tried.model or None,
            "usd": tried.usd,
            "prompts": list(tried.prompts) or None,
            "status": tried.status,
            "request_id": call.request_id or None,
            "provider": call.provider or None,
            "model_version": call.model_version or None,
            "served_by": call.served_by or None,
            "response_id": call.response_id or None,
            # Only an answer says whether another model than the one asked gave it.
            "fell_back": call.fell_back if tried.status == ANSWERED else None,
            # Only an answer can be one the gateway kept.
            "cache_hit": call.cache_hit if tried.status == ANSWERED else None,
            "event": identifier(tried.event) or None,
            "goal_id": identifier(tried.goal_id) or None,
            "task_id": identifier(tried.task_id) or None,
            "repo": identifier(tried.repo) or None,
        }
        with db.session(self._WORK, autocommit=True) as conn:
            if row["task_id"] and not row["goal_id"]:
                # The row rules go by the goal, so a task's row names its task's.
                row["goal_id"] = (task_rows.goal_and_caller(conn, tried.task_id) or {}).get("goal_id")
            conn.execute(
                "INSERT INTO planner.model_spend (purpose, payer, model, usd, prompts, status, request_id, provider, "
                "model_version, served_by, response_id, fell_back, cache_hit, event, goal_id, task_id, repo) VALUES "
                "(%(purpose)s, %(payer)s, %(model)s, %(usd)s, %(prompts)s, %(status)s, %(request_id)s, %(provider)s, "
                "%(model_version)s, %(served_by)s, %(response_id)s, %(fell_back)s, %(cache_hit)s, %(event)s, "
                "%(goal_id)s, %(task_id)s, %(repo)s)",
                row,
            )


class Memory(Ledger):
    """A ledger held in memory, for a test of a feature that calls a model: the feature's test needs no
    database, and reads `rows` to see what its calls cost."""

    def __init__(self) -> None:
        self.rows: list[tuple[datetime, str, str | None, str, Decimal]] = []
        # The prompts each row's call used (Prompt.used), in the rows' order.
        self.prompts: list[tuple[str, ...]] = []
        # The whole of each row, in the rows' order.
        self.tries: list[Try] = []

    def spent(self, purposes: tuple[str, ...], since: datetime, *, payer: str | None = None) -> Decimal:
        return sum(
            (
                usd
                for at, purpose, who, _, usd in self.rows
                if at >= since and (payer is None or who == payer) and (not purposes or purpose.startswith(purposes))
            ),
            Decimal(0),
        )

    def add(self, tried: Try) -> None:
        self.rows.append((datetime.now(UTC), tried.purpose, tried.payer, tried.model, tried.usd))
        self.prompts.append(tried.prompts)
        self.tries.append(tried)


ledger: Ledger = Ledger()


def spent(purposes: tuple[str, ...], since: datetime, *, payer: str | None = None) -> Decimal:
    """What these calls cost since a time, across all payers unless one is named."""
    return ledger.spent(purposes, since, payer=payer)


def saved(conn: psycopg.Connection, since: datetime, after: int, limit: int) -> list[Saved]:
    """The tries saved at `since` or later whose id is over `after`, in the order of their ids. conn: one that reads as
    the deployment (Work.for_deployment), since the row rules leave another user's goals out of a user's read."""
    rows = conn.execute(
        "SELECT id, at, purpose, payer, model, usd, status, served_by, event, goal_id, task_id, repo "
        "FROM planner.model_spend WHERE at >= %s AND id > %s ORDER BY id LIMIT %s",
        (since, after, limit),
    ).fetchall()
    return [
        Saved(
            id=found,
            at=at,
            tried=Try(
                purpose=purpose,
                payer=payer,
                model=model or "",
                usd=usd,
                status=status or ANSWERED,
                call=CallProvenance(served_by=served_by or ""),
                event=event or "",
                goal_id=goal_id or "",
                task_id=task_id or "",
                repo=repo or "",
            ),
        )
        for found, at, purpose, payer, model, usd, status, served_by, event, goal_id, task_id, repo in rows
    ]


def latest_costs(
    conn: psycopg.Connection, since: datetime, until: datetime
) -> list[tuple[str | None, str | None, str | None, datetime]]:
    """The last paid call per goal, task and payer in the window. A free call or a lost answer is no spend."""
    return conn.execute(
        "SELECT goal_id, task_id, payer, max(at) FROM planner.model_spend "
        "WHERE at BETWEEN %s AND %s AND usd > 0 GROUP BY goal_id, task_id, payer",
        (since, until),
    ).fetchall()


def saved_usd(conn: psycopg.Connection, request_ids: list[str], since: datetime) -> dict[str, Decimal]:
    """What the rows saved at `since` or later hold of the cost of each of these requests to the gateway, for those that
    have one. A conversation is one request with many rows. conn: as `saved`."""
    rows = conn.execute(
        "SELECT request_id, sum(usd) FROM planner.model_spend WHERE request_id = ANY(%s) AND at >= %s GROUP BY 1",
        (request_ids, since),
    ).fetchall()
    return {request_id: usd for request_id, usd in rows}


def saved_at(
    conn: psycopg.Connection, event_type: str, usd: Decimal, after: datetime, before: datetime
) -> datetime | None:
    """When the newest try between two times was saved that cost this much and has its cost recorded on an event of
    this type. None for none. conn: as `saved`."""
    row = conn.execute(
        "SELECT max(at) FROM planner.model_spend WHERE event = %s AND usd = %s AND at > %s AND at <= %s",
        (event_type, usd, after, before),
    ).fetchone()
    return row[0] if row else None


def allow(work: Work, purpose: str, now: datetime | None = None) -> None:
    """Says whether a model call for this purpose may be made now.

    Raises:
        OverLimit: A limit that covers the purpose is reached. The message says which, and how to raise it.
        errors.Fault: The totals cannot be read. A call is refused when its limit cannot be checked.
    """
    at = now or datetime.now(UTC)
    for rule in limits():
        if not rule.covers(purpose):
            continue
        most = rule.most()
        if most is None:
            continue
        try:
            total = rule.total(work, at)
        except Exception as err:
            raise errors.Fault(
                f"Muxxy could not read what {rule.says} has spent, so no model was called.",
                "Try again, and tell a sysadmin if it happens twice.",
            ) from err
        if total >= most:
            raise OverLimit(rule, total, most)


def over(work: Work, purpose: str) -> OverLimit | None:
    """The limit a call for this purpose would be refused by now, or None: for a feature that says so before it
    asks. Totals that cannot be read answer None here, and the call itself is then refused."""
    try:
        allow(work, purpose)
    except OverLimit as err:
        return err
    except errors.Fault:
        return None
    return None


# The cost event a model call's cost is recorded on, while the code that records it makes the call (recorded_on).
_recorded_on: ContextVar[str] = ContextVar("mh_recorded_on", default="")
# How the gateway's cost record names a call whose cost a Muxxy event records: "recorded:<event type>".
RECORDED = "recorded:"


@contextmanager
def recorded_on(event_type: str) -> Iterator[None]:
    """Says that the model calls made inside have their cost recorded on the event `event_type`. Each call's row and
    its gateway record (`workflow`) name the event, so the Costs page counts the call as a cost of that event's kind
    (costs/call_source.py)."""
    token = _recorded_on.set(event_type)
    try:
        yield
    finally:
        _recorded_on.reset(token)


def records(event_type: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """A decorator for an async function that makes model calls and records their cost on the event
    `event_type`: each call it makes is recorded_on that event."""

    def wrap(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        async def run(*args: Any, **kwargs: Any) -> Any:
            with recorded_on(event_type):
                return await fn(*args, **kwargs)

        return run

    return wrap


# The tries recorded so far inside `counted`, or None outside it.
_counted: ContextVar[list[Try] | None] = ContextVar("mh_counted", default=None)


@contextmanager
def counted() -> Iterator[list[Try]]:
    """The tries of the model calls made inside, each added as it is recorded. For code that records what its calls cost
    however they end: a call that fails after the model answered gives no `ai.Answer` to read the cost from."""
    tries: list[Try] = []
    token = _counted.set(tries)
    try:
        yield tries
    finally:
        _counted.reset(token)


def workflow(job: str) -> str:
    """What a model call names as its workflow to the gateway, which its cost record keeps: the event its cost is
    recorded on, as "recorded:<event type>", or else the job it is made for."""
    event = _recorded_on.get()
    return f"{RECORDED}{event}" if event else job


def event_of(workflow: str) -> str:
    """The event a workflow names (`workflow`), or none for one that names a job."""
    return workflow.removeprefix(RECORDED) if workflow.startswith(RECORDED) else ""


def record(
    work: Work,
    purpose: str,
    usd: Any,
    model: str = "",
    used: list[str] | None = None,
    *,
    status: str = ANSWERED,
    call: CallProvenance | None = None,
) -> None:
    """Records one try of a model call: what it cost, the prompts it used (prompts.Prompt.used), which call it was
    (call_provenance.py) and what became of it. The work says who paid, and the goal, the task and the repo it was
    about. A try that cannot be recorded is logged as Muxxy's fault: it already happened, and the totals and the Costs
    page are short by it."""
    cost = amount(usd)
    try:
        tried = Try(
            purpose=purpose,
            payer=work.payer,
            model=model,
            usd=cost,
            prompts=tuple(used or ()),
            status=status,
            call=call or CallProvenance(),
            event=_recorded_on.get(),
            goal_id=work.goal_id,
            task_id=work.task_id,
            repo=work.repo,
        )
        if (tries := _counted.get()) is not None:
            tries.append(tried)
        ledger.add(tried)
    except Exception as err:  # noqa: BLE001 - the call stands; its cost is missing from the totals
        log.error(
            "could not record the %s a %s call cost, so the spend limits count less than was spent: %s: %s",
            display.money(cost),
            purpose,
            type(err).__name__,
            err,
            extra={"problem": "defect"},
        )


limit(
    Limit(
        name="model calls",
        says="Muxxy's own model calls",
        window_says="in the last 24 hours",
        raise_it="Wait until older calls are 24 hours old. A sysadmin can raise Cap on Muxxy's model calls in 24 hours.",
        purposes=(),
        since=last_day,
        most=lambda: _model_calls_most(),
        fix_at="config:advanced",
        fix_field="model_calls_day_usd",
    )
)


def _model_calls_most() -> Decimal:
    from meta_harness.config import advanced

    return Decimal(advanced.value("model_calls_day_usd"))


def check_settings() -> None:
    """Reads every limit's amount once, at startup, so a bad one is reported then (fallback.py, config/advanced.py)."""
    for rule in limits():
        rule.most()
