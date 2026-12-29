"""The Costs page counts each of Muxxy's own model calls once: from the row it left, or, for one saved before the rows
counted, from the event or the gateway's record that holds its cost."""

import ast
import contextlib
import functools
import json
import re
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

from meta_harness import ai, db, retrying, spend, user_keys
from meta_harness.config import ai_models
from meta_harness.costs import activity, call_source, gateway_source, model_source
from meta_harness.costs import api as costs_api
from meta_harness.planner.service import create_app
from meta_harness.run_service import writing
from meta_harness.work import Work

from .test_costs import GOALS, SERVICE, TASKS, Events, Tasks, clean, goals_there, migrated  # noqa: F401 - fixtures

SRC = Path(__file__).resolve().parents[2] / "src/meta_harness"
DAVE, PAT = "dave@example.com", "pat@example.com"
HAIKU = "claude:claude-haiku-5"
SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}}
# When the rows begin to count, in the tests that set it themselves.
SINCE = datetime(2026, 12, 20, 12, tzinfo=UTC)


@pytest.fixture
def conn(clean: None) -> Iterator[psycopg.Connection]:  # noqa: F811
    """A connection that reads and writes everything, with no cost, harvest, row or moment saved."""
    with db.connect(autocommit=True) as held:
        yield held


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    """Muxxy's calls leave their rows in Postgres, and one that is tried again waits for nothing."""

    async def no_wait(seconds: float) -> None:
        return None

    monkeypatch.setattr(spend, "ledger", spend.Ledger())
    monkeypatch.setattr(retrying, "_async_sleep", no_wait)
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "gw")


async def _call(work: Work, job: str, *answers: str | Exception, purpose: str | None = None) -> None:
    """One call through ai.py whose tries meet these answers in turn: what a failed one cost, as "failed 0.01", an
    error with no answer, or what the answered one cost."""
    left = iter(answers)

    def handler(request: httpx.Request) -> httpx.Response:
        given = next(left)
        if isinstance(given, Exception):
            raise given
        usd, failed = given.removeprefix("failed "), given.startswith("failed ")
        return httpx.Response(
            503 if failed else 200, json={"data": {"text": "x"}, "finish_reason": "complete", "usd_total": usd}
        )

    with contextlib.suppress(ai.AiError):
        await ai.ask(
            work, job, HAIKU, "s", "p", SCHEMA, max_tokens=9, purpose=purpose, transport=httpx.MockTransport(handler)
        )


def _harvest(conn: psycopg.Connection, since: datetime | None, hourly: bool = False) -> int:
    return call_source.harvest(conn, since, TASKS.get, GOALS.get, hourly=hourly)


def _page(conn: psycopg.Connection, table: str = "daily_cost") -> list[tuple]:
    """What a table holds: each cost's kind, activity, goal, task, repo and user, with its dollars."""
    return conn.execute(
        f"SELECT item, activity, goal_id, task_id, repo, operator, sum(usd)::text FROM costs.{table} "
        "GROUP BY 1, 2, 3, 4, 5, 6 ORDER BY 1, 2, 3, 6"
    ).fetchall()


async def test_every_try_of_every_call_counts_once_on_its_own_kind_goal_and_user(
    conn: psycopg.Connection, gateway: None
) -> None:
    since = datetime.now(UTC) - timedelta(minutes=1)
    # Pat pays for calls about Dave's goal: a goal's and a task's cost is its owner's.
    daves = Work.for_deployment("a test").paid_by(PAT).on("g-a")
    with spend.recorded_on("issue_sized"):
        await _call(daves, "size", "0.0200")
        await _call(daves, "clean_up", "0.0010", purpose=writing.SPEND)
    with spend.recorded_on("narrative_written"):
        # The feature rejects the first answer and asks again: two calls, one event.
        await _call(daves, "report", "0.0300", purpose="narratives")
        await _call(daves, "report", "0.0400", purpose="narratives")
    with spend.recorded_on("failure_diagnosed"):
        await _call(daves.on(task_id="t-1"), "report", "failed 0.0050", "0.0070")
        await _call(daves.on(task_id="t-1"), "report", httpx.ReadError("gone"))
    mine = Work.for_deployment("a test").paid_by(PAT).about("acme/web")
    await _call(mine, "write", "0.0600", purpose="lessons")

    assert _harvest(conn, since) == 8 and _harvest(conn, since) == 0
    expected = [
        ("narratives", "report", "g-a", "", "o/r", DAVE, "0.070000"),
        # Both tries of the task's call. The one that lost its answer has no cost to show.
        ("planning", "report", "g-a", "t-1", "o/r", DAVE, "0.012000"),
        ("planning", "size", "g-a", "", "o/r", DAVE, "0.020000"),
        ("planning", "write", "", "", "acme/web", PAT, "0.060000"),
        ("writing", "clean_up", "g-a", "", "o/r", DAVE, "0.001000"),
    ]
    assert _page(conn) == expected
    assert _harvest(conn, since, hourly=True) == 8 and _harvest(conn, since, hourly=True) == 0
    assert _page(conn, "hourly_cost") == expected, "the hours add up to the days"


def _row(conn: psycopg.Connection, at: datetime, usd: str, **columns: str) -> int:
    """A try's row, saved at a time."""
    given = {"purpose": "size", "model": HAIKU, "status": spend.ANSWERED, "at": at, "usd": usd, **columns}
    row = conn.execute(
        f"INSERT INTO planner.model_spend ({', '.join(given)}) VALUES ({', '.join(['%s'] * len(given))}) RETURNING id",
        list(given.values()),
    ).fetchone()
    assert row is not None
    return row[0]


def test_a_cost_has_the_day_the_hour_and_the_model_of_the_try_that_answered(conn: psycopg.Connection) -> None:
    late = datetime(2026, 12, 20, 23, 59, tzinfo=UTC)
    _row(conn, late, "0.01", served_by="openai:gpt-fallback")
    _row(conn, late + timedelta(minutes=2), "0.02")
    _harvest(conn, SINCE)
    _harvest(conn, SINCE, hourly=True)
    assert conn.execute("SELECT day::text, engine, model, usd FROM costs.daily_cost ORDER BY day").fetchall() == [
        ("2026-12-20", "openai", "gpt-fallback", Decimal("0.01")),
        ("2026-12-21", "claude", "claude-haiku-5", Decimal("0.02")),
    ]
    hours = conn.execute("SELECT to_char(hour AT TIME ZONE 'UTC', 'DD HH24') FROM costs.hourly_cost ORDER BY 1")
    assert hours.fetchall() == [("20 23",), ("21 00",)]


def test_a_row_committed_after_one_with_a_higher_id_is_counted_once(conn: psycopg.Connection) -> None:
    first = _row(conn, SINCE, "0.01")
    second = _row(conn, SINCE, "0.02")
    late = conn.execute("DELETE FROM planner.model_spend WHERE id = %s RETURNING *", (first,)).fetchone()
    assert late is not None and first < second
    assert _harvest(conn, SINCE) == 1
    conn.execute(f"INSERT INTO planner.model_spend VALUES ({', '.join(['%s'] * len(late))})", late)
    assert _harvest(conn, SINCE) == 1 and _harvest(conn, SINCE) == 0


# The change of what counts a call: from its event or the gateway's record of it, to its row.

BEFORE, AFTER = SINCE - timedelta(seconds=20), SINCE + timedelta(seconds=20)


def _recorded(request_id: str, at: datetime, usd: str, workflow: str = "talk", **fields: str) -> dict[str, Any]:
    """The gateway's record of a request."""
    return {
        "event": "ai_api_request_cost",
        "request_id": request_id,
        "status": "ok",
        "started_at_utc": at.isoformat(),
        "workflow_id": workflow,
        "caller_id": "meta-harness:" + user_keys.user_id(PAT),
        "total_usd": usd,
        **fields,
    }


class World:
    """The rows, the events and the gateway's cost file of some calls, and a harvest of all three."""

    def __init__(self, conn: psycopg.Connection, log: Path) -> None:
        self.conn, self.log, self.events = conn, log, Events()
        log.write_text("")

    def event(self, event_type: str, at: datetime, usd: str, **payload: Any) -> None:
        payload = {"goal_id": "g-a", "model": HAIKU, "usd_cost": usd, **payload}
        self.events.add(event_type, payload, time_utc=at.isoformat())

    def record(self, *args: Any, **fields: str) -> None:
        with self.log.open("a") as file:
            file.write(json.dumps(_recorded(*args, **fields)) + "\n")

    def harvest(self, since: datetime | None) -> None:
        for hourly in (False, True):
            model_source.harvest(self.conn, self.events, TASKS.get, GOALS.get, hourly=hourly, since=since)
            call_source.harvest(self.conn, since, TASKS.get, GOALS.get, hourly=hourly)
            gateway_source.harvest(self.conn, str(self.log), {}, hourly=hourly, since=since)

    def total(self) -> str:
        """What the page shows, in both tables."""
        (days,) = self.conn.execute("SELECT coalesce(sum(usd), 0) FROM costs.daily_cost").fetchone()
        (hours,) = self.conn.execute("SELECT coalesce(sum(usd), 0) FROM costs.hourly_cost").fetchone()
        assert days == hours
        return f"{days.normalize():f}"


def _event_before(world: World) -> None:
    _row(world.conn, BEFORE, "0.01", event="issue_sized")
    world.event("issue_sized", BEFORE + timedelta(seconds=1), "0.01")


def _event_comes_after(world: World) -> None:
    _row(world.conn, BEFORE, "0.01", event="issue_sized")
    world.event("issue_sized", AFTER, "0.01")


def _both_after(world: World) -> None:
    _row(world.conn, AFTER, "0.01", event="issue_sized")
    world.event("issue_sized", AFTER + timedelta(seconds=1), "0.01")


def _long_after(world: World) -> None:
    _row(world.conn, SINCE + timedelta(hours=2), "0.01", event="issue_sized")
    world.event("issue_sized", SINCE + timedelta(hours=2, seconds=1), "0.01")


def _one_of_each_side(world: World) -> None:
    """Two calls of one cost, each with its event after the moment."""
    _event_comes_after(world)
    _row(world.conn, AFTER + timedelta(seconds=20), "0.01", event="issue_sized")
    world.event("issue_sized", AFTER + timedelta(seconds=21), "0.01")


def _rewrite_after_its_update(world: World) -> None:
    _row(world.conn, BEFORE, "0.007", purpose="report", event="goal_update_written")
    _row(world.conn, AFTER, "0.003", purpose="writing", event="goal_update_written")
    passed = {"model": HAIKU, "usd_cost": "0.003"}
    world.event("goal_update_written", AFTER + timedelta(seconds=1), "0.007", writing=passed)


def _no_event_before(world: World) -> None:
    _row(world.conn, BEFORE, "0.01", purpose="write", request_id="a")
    world.record("a", BEFORE - timedelta(seconds=5), "0.01", "write")


def _no_event_saved_after(world: World) -> None:
    _row(world.conn, AFTER, "0.01", purpose="write", request_id="a")
    world.record("a", BEFORE, "0.01", "write")


def _no_event_after(world: World) -> None:
    _row(world.conn, AFTER + timedelta(seconds=9), "0.01", purpose="write", request_id="a")
    world.record("a", AFTER, "0.01", "write")


def _record_read_before_its_row(world: World) -> None:
    """The gateway writes its record as it answers, and the row is saved a moment later."""
    world.record("a", AFTER, "0.01", "write")
    world.harvest(SINCE)
    _row(world.conn, AFTER + timedelta(seconds=9), "0.01", purpose="write", request_id="a")


def _conversation_across(world: World) -> None:
    """One request, saved as it goes."""
    for at, usd in ((BEFORE, "0.004"), (AFTER, "0.005"), (AFTER + timedelta(seconds=9), "0.001")):
        _row(world.conn, at, usd, purpose="talk", request_id="a")
    world.record("a", BEFORE - timedelta(minutes=2), "0.010")


def _failed_for_an_event(world: World) -> None:
    for request_id, at in (("a", BEFORE), ("b", AFTER)):
        _row(world.conn, at, "0.005", status=spend.FAILED, event="issue_sized", request_id=request_id)
        world.record(request_id, at, "0.005", spend.RECORDED + "issue_sized", status="error")


CASES = [
    _event_before,
    _event_comes_after,
    _both_after,
    _long_after,
    _rewrite_after_its_update,
    _no_event_before,
    _no_event_saved_after,
    _no_event_after,
    _record_read_before_its_row,
    _conversation_across,
    _failed_for_an_event,
]


@pytest.mark.parametrize("calls", [*CASES, _one_of_each_side], ids=lambda calls: calls.__name__.strip("_"))
def test_a_call_near_the_change_counts_once_whichever_side_it_is_on(
    conn: psycopg.Connection, tmp_path: Path, calls: Callable[[World], None]
) -> None:
    world = World(conn, tmp_path / "cost-events.jsonl")
    calls(world)
    expected = "0.02" if calls is _one_of_each_side else "0.01"
    world.harvest(SINCE)
    assert world.total() == expected
    world.harvest(SINCE)
    assert world.total() == expected, "a second harvest adds nothing"
    # A replay from the start counts by the same moment.
    for table in ("daily_cost", "hourly_cost", "harvest", "counted_event"):
        conn.execute(f"DELETE FROM costs.{table}")
    world.harvest(SINCE)
    assert world.total() == expected


def test_a_harvest_before_the_moment_is_set_leaves_nothing_to_count_twice(
    conn: psycopg.Connection, tmp_path: Path
) -> None:
    world = World(conn, tmp_path / "cost-events.jsonl")
    _event_before(world)
    _no_event_before(world)
    world.harvest(None)
    assert world.total() == "0.02", "counted from its event and from the gateway's record"
    _both_after(world)
    _no_event_after(world)
    world.harvest(SINCE)
    assert world.total() == "0.04"


def test_a_run_and_the_routers_classifier_count_from_their_events_for_good(conn: psycopg.Connection) -> None:
    events, at = Events(), (SINCE + timedelta(days=30)).isoformat()
    events.add("attempt_finished", {"spent_usd": "2.50", "candidate": f"x/{HAIKU}"}, task_id="t-1", time_utc=at)
    events.add("task_routed", {"classifier_usd": "0.002", "classifier": HAIKU}, task_id="t-1", time_utc=at)
    model_source.harvest(conn, events, TASKS.get, GOALS.get, since=SINCE)
    assert _page(conn) == [
        ("task", "classify", "g-a", "t-1", "o/r", DAVE, "0.002000"),
        ("task", "coding", "g-a", "t-1", "o/r", DAVE, "2.500000"),
    ]


def test_the_moment_is_set_once_ahead_of_every_harvest_by_a_planner_that_has_run_long_enough(
    conn: psycopg.Connection,
) -> None:
    assert call_source.counted_from(conn, settled=False) is None
    began = datetime.now(UTC)
    since = call_source.counted_from(conn, settled=True)
    assert since is not None and since - began > timedelta(minutes=9), "a harvest that read none set ends before it"
    assert call_source.counted_from(conn, settled=True) == since == call_source.counted_from(conn, settled=False)


@pytest.fixture
def app(conn: psycopg.Connection, goals_there: None) -> Any:  # noqa: F811
    return create_app(
        Events(), None, Tasks(TASKS), operator_keys={}, service_keys={"svc-key": "edge"}, sweep_seconds=0
    )  # fmt: skip


def _as(who: str, role: str) -> dict[str, str]:
    return {**SERVICE, "X-MH-Actor": who, "X-MH-Role": role}


@pytest.mark.parametrize("ran", [call_source.SETTLED, timedelta(minutes=59)])
def test_a_planner_sets_the_moment_only_once_it_has_run_for_an_hour(
    app: Any, conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch, ran: timedelta
) -> None:
    now = costs_api.time.monotonic()
    monkeypatch.setattr(costs_api.time, "monotonic", lambda: now + ran.total_seconds() + 30)
    with TestClient(app) as client:
        assert client.post("/v1/costs/harvest", headers=_as(DAVE, "admin")).status_code == 200
    assert (call_source.counted_from(conn, settled=False) is not None) == (ran >= call_source.SETTLED)


def test_a_user_sees_what_their_own_goals_calls_and_their_own_calls_cost_and_no_others(
    app: Any, conn: psycopg.Connection
) -> None:
    conn.execute("INSERT INTO costs.calls_counted_from (at) VALUES (%s)", (SINCE,))
    _row(conn, AFTER, "0.01", payer=PAT, goal_id="g-a", event="issue_sized")
    _row(conn, AFTER, "0.02", payer=DAVE, goal_id="g-b", event="issue_sized")
    # What Agent Chat spent, under each purpose its calls had.
    _row(conn, AFTER, "0.03", payer=PAT, purpose="chatroom", repo="acme/web")
    _row(conn, AFTER, "0.01", payer=PAT, purpose="decision", repo="acme/web")
    _row(conn, AFTER, "0.08", purpose="health_check")
    span = {"from": "2026-12-20", "to": "2026-12-20"}
    with TestClient(app) as client:
        # An admin reads their own goals and a sysadmin's. The harvest they ask for reads every user's rows.
        assert client.post("/v1/costs/harvest", headers=_as(DAVE, "admin")).json()["harvested"]["calls"] == 5

        def seen(who: str, role: str = "user") -> tuple[float, set[str]]:
            found = client.get("/v1/costs", params={**span, "group_by": "kind"}, headers=_as(who, role)).json()
            return found["total"], {one["key"] for one in found["series"]}

        assert seen(PAT) == (0.02, {"planning"}), "a cost of no goal is for whoever reads every user's costs"
        assert seen(DAVE) == (0.01, {"planning"})
        assert seen(DAVE, "admin") == (0.15, {"planning", "chatroom", "health"})


# Every purpose a call can have, found in the code, so a new one cannot be shown as Other.


@functools.cache
def _trees() -> dict[Path, ast.Module]:
    return {path: ast.parse(path.read_text(encoding="utf-8")) for path in SRC.rglob("*.py")}


def _functions(tree: ast.Module) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)]


def _name(call: ast.Call) -> str:
    return call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", "")


def _given(call: ast.Call, name: str, position: int) -> ast.expr | None:
    """The argument of a call by its name, or by its place."""
    named = next((keyword.value for keyword in call.keywords if keyword.arg == name), None)
    return named or (call.args[position] if len(call.args) > position else None)


def _constant(path: Path, name: str) -> set[str]:
    """The string a module's constant is."""
    return {
        node.value.value
        for node in _trees()[path].body
        if isinstance(node, ast.Assign) and name in [getattr(target, "id", "") for target in node.targets]
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
    }


def _strings(
    path: Path, inside: ast.Module | ast.FunctionDef | ast.AsyncFunctionDef, given: ast.expr | None
) -> set[str]:
    """Every string an argument can be: a literal, a constant of its module or another, either side of an `or` or an
    `if`, or, for a parameter of the function it is in, what each caller of that function gives it and its default."""
    if isinstance(given, ast.Constant):
        return {given.value} if isinstance(given.value, str) else set()
    if isinstance(given, ast.BoolOp | ast.IfExp):
        sides = given.values if isinstance(given, ast.BoolOp) else [given.body, given.orelse]
        return {found for side in sides for found in _strings(path, inside, side)}
    if isinstance(given, ast.Attribute) and isinstance(given.value, ast.Name):
        return {found for other in _trees() if other.stem == given.value.id for found in _constant(other, given.attr)}
    assert isinstance(given, ast.Name), f"{path}: write a call's purpose as a string or a constant"
    if isinstance(inside, ast.Module):
        return _constant(path, given.id)
    taken = [*inside.args.posonlyargs, *inside.args.args]
    names = [arg.arg for arg in taken]
    if given.id not in [*names, *(arg.arg for arg in inside.args.kwonlyargs)]:
        return _constant(path, given.id)
    defaults = dict(zip(names[len(names) - len(inside.args.defaults) :], inside.args.defaults, strict=True))
    defaults |= {
        arg.arg: value
        for arg, value in zip(inside.args.kwonlyargs, inside.args.kw_defaults, strict=True)
        if value is not None
    }
    position = names.index(given.id) if given.id in names else 99
    found = _strings(path, inside, defaults[given.id]) if given.id in defaults else set()
    for other, tree in _trees().items():
        # A name in one module is another function's in the next: a caller names the function's module, or is in it.
        for call, within in _calls(tree):
            of_module = isinstance(call.func, ast.Attribute) and getattr(call.func.value, "id", "") == path.stem
            if _name(call) == inside.name and (of_module or other == path):
                if (passed := _given(call, given.id, position)) is not None:
                    found |= _strings(other, within, passed)
    return found


@functools.cache
def _calls(tree: ast.Module) -> list[tuple[ast.Call, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Each call in a module, with the innermost function it is in."""
    owner: dict[int, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for function in _functions(tree):  # An outer function comes before the ones inside it.
        owner |= {id(node): function for node in ast.walk(function) if isinstance(node, ast.Call)}
    return [(node, owner.get(id(node), tree)) for node in ast.walk(tree) if isinstance(node, ast.Call)]


# Each way to call a model through ai.py, with the place its job has among its arguments. None: its purpose is ai.py's.
WAYS: dict[str, int | None] = {"ask": 1, "embed": 1, "hear": None, "converse": None}
# The module whose own `ask` makes the call through ai.ask for its caller, with the job and the purpose in the same
# places. Each caller of it counts here, and its one call to ai.ask, which has no purpose of its own, does not.
FOR_ITS_CALLER = "skill_chain"


def _purposes() -> dict[str, str]:
    """Each purpose a call in the code can have, with where the call is."""
    found = {ai.SPEECH: "ai.hear", ai.TALK: "ai.converse"}
    ways = {f"ai.{way}" for way, job in WAYS.items() if job is not None} | {f"{FOR_ITS_CALLER}.ask"}
    for path, tree in _trees().items():
        for call, inside in _calls(tree):
            if path.stem == FOR_ITS_CALLER or ast.unparse(call.func) not in ways:
                continue
            job = WAYS[_name(call)]
            assert job is not None
            where = f"{path.relative_to(SRC)}:{call.lineno}"
            purposes = _strings(path, inside, _given(call, "purpose", 99) or _given(call, "job", job))
            assert purposes, f"{where}: no purpose was found for this call"
            found |= dict.fromkeys(purposes, where)
    return found


def test_every_purpose_a_call_can_have_has_a_kind_and_an_activity() -> None:
    found = _purposes()
    # Purposes given each way the code gives one: as a job, a string, a constant, a parameter and a parameter's default.
    assert {"size", "lessons", "writing", "narratives", "health_issue", "health_check", "embed"} <= set(found)
    jobs = {job.key: "config/ai_models.py" for job in ai_models.JOBS}
    unnamed = {
        p: at for p, at in {**jobs, **found}.items() if p not in call_source.KINDS or not activity.of_workflow(p)
    }
    assert not unnamed, "give each purpose its kind in call_source.KINDS and its activity in activity.OF_WORKFLOW"


def test_a_call_to_a_model_is_made_in_one_of_the_ways_whose_purposes_are_checked() -> None:
    """ai.py's functions that record a call are the ones in WAYS: a new one is added there."""
    tree = _trees()[SRC / "ai.py"]
    records = {"_Tries", "Conversation"}
    made = {
        f.name for f in _functions(tree) if any(_name(c) in records for c in ast.walk(f) if isinstance(c, ast.Call))
    }
    assert {name for name in made if not name.startswith("_")} == set(WAYS)
    imported = [
        str(path.relative_to(SRC))
        for path in _trees()
        if re.search(rf"(from|import) meta_harness\.(ai|{FOR_ITS_CALLER})\b", path.read_text(encoding="utf-8"))
    ]
    assert not imported, "import ai or skill_chain and call its ask, so the check above finds the call"


def test_every_event_a_call_is_recorded_on_has_an_activity() -> None:
    marked = {
        str(call.args[0].value): str(path.relative_to(SRC))
        for path, tree in _trees().items()
        for call, _ in _calls(tree)
        if _name(call) in ("records", "recorded_on") and call.args and isinstance(call.args[0], ast.Constant)
    }
    assert "issue_sized" in marked
    assert not {event: at for event, at in marked.items() if event not in activity.OF_EVENT}
