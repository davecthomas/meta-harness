"""Background work runs under meta_harness/passes.py: named, its failure recorded and logged, never lost."""

import asyncio
import logging
import re
import time
import uuid
from pathlib import Path

import psycopg
import pytest

from meta_harness import db, migrations, passes, work

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
# A workflow's tasks are Temporal's: it replays them, and a workflow may not log, keep time or hold state here.
TEMPORALS = {"run_service/workflows.py"}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(passes, "_statuses", {})


@pytest.fixture
def name(conn) -> str:
    """A pass of this test's own, in a migrated database."""
    migrations.apply(conn)
    return f"test pass {uuid.uuid4().hex[:8]}"


async def test_a_turn_that_fails_is_recorded_and_logged_and_the_next_still_runs(caplog):
    turns = []

    async def turn() -> None:
        turns.append(work.current())
        if len(turns) == 1:
            raise RuntimeError("the tracker is down")

    with caplog.at_level(logging.ERROR):
        task = passes.every("sweep", 0, turn)
        while len(turns) < 2:
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        passes.stop(task)
    found = passes.status("sweep")
    assert found.failures == 1 and found.runs >= 2
    assert any(
        r.name == "meta_harness.passes.sweep" and "the tracker is down" in r.getMessage() for r in caplog.records
    )
    # Each turn is the deployment's own work, by name: who pays and who it reads as are said.
    assert turns[0].named and turns[0].payer_named and turns[0].payer is None


async def test_a_pass_asks_its_function_for_the_pace_before_each_wait(caplog):
    # A setting saved while the service runs sets the next wait, with no restart (the label watch's pace).
    setting = {"seconds": 0.0}
    asked: list[float] = []
    turns: list[int] = []

    def pace() -> float:
        asked.append(setting["seconds"])
        return setting["seconds"]

    async def turn() -> None:
        turns.append(len(turns))
        if len(turns) == 2:
            setting["seconds"] = 0.001

    task = passes.every("paced", pace, turn)
    while len(turns) < 3:
        await asyncio.sleep(0.001)
    passes.stop(task)
    assert asked[:2] == [0.0, 0.001], "asked before each wait, so the second wait is the saved value"

    def broken() -> float:
        raise RuntimeError("the database is down")

    with caplog.at_level(logging.ERROR):
        assert await passes._pace("paced", broken) == passes.PACE_FAILED_SECONDS
        assert await passes._pace("paced", 5) == 5
    assert any("the pass paced could not read how long to wait" in r.getMessage() for r in caplog.records)


async def test_a_pass_says_why_it_last_failed_until_a_turn_works():
    async def fails() -> None:
        raise RuntimeError("no room")

    async def works() -> str:
        return "done"

    assert await passes.part("harvest", fails) is None
    assert passes.status("harvest").failing == 1 and "no room" in passes.status("harvest").last_error
    assert await passes.part("harvest", works) == "done"
    assert passes.status("harvest").failing == 0 and passes.status("harvest").last_error == ""
    assert [s["name"] for s in passes.statuses()] == ["harvest"]


async def test_work_started_behind_a_request_keeps_its_work_and_its_failure(caplog):
    seen = []

    async def behind() -> None:
        seen.append(work.current().payer)
        raise RuntimeError("lost before")

    with work.Work.as_user("ana@example.com").run(), caplog.at_level(logging.ERROR):
        task = passes.once("sweep of one goal", behind())
    assert await task is None
    assert seen == ["ana@example.com"]
    assert passes.status("sweep of one goal").failures == 1
    assert any("lost before" in r.getMessage() for r in caplog.records)


async def test_awaited_work_keeps_its_work_gives_its_answer_and_raises_its_failure_to_the_awaiter(caplog):
    async def answers() -> str:
        return work.current().payer or ""

    async def fails() -> None:
        raise RuntimeError("the tracker is down")

    with work.Work.as_user("ana@example.com").run(), caplog.at_level(logging.ERROR):
        answer = passes.awaited("issue search", answers())
        failing = passes.awaited("issue search", fails())
    assert await answer == "ana@example.com"
    with pytest.raises(RuntimeError, match="the tracker is down"):
        await failing
    found = passes.status("issue search")
    assert (found.runs, found.failures, found.last_error) == (2, 1, "the tracker is down")
    assert not caplog.records, "the awaiter reports the failure, so it is logged once, there"


async def test_of_two_sides_the_first_to_end_ends_both_and_its_failure_is_the_awaiters():
    """The two directions of a socket: either side ending ends the exchange, and nothing of the other runs on."""
    stopped: list[str] = []

    async def waits(name: str) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.append(name)
            raise

    async def ends() -> str:
        return "closed"

    async def fails() -> None:
        raise RuntimeError("the socket was lost")

    other = passes.awaited("socket: up", waits("up"))
    ended = await passes.first(other, passes.awaited("socket: down", ends()))
    assert ended.result() == "closed" and other.cancelled() and stopped == ["up"]

    lost = await passes.first(passes.awaited("socket: up", waits("up")), passes.awaited("socket: down", fails()))
    with pytest.raises(RuntimeError, match="the socket was lost"):
        lost.result()
    assert stopped == ["up", "up"]
    # Stopping what has already stopped, or nothing at all, is harmless.
    await passes.ended(other, None)


async def test_reads_side_by_side_give_their_answers_in_order_and_the_first_failure_stops_the_rest():
    """A page's reads of one code host: a failed read leaves no other calling the host in the background, and the
    failure shown does not hang on which read ended first."""

    async def answer(value: str, seconds: float) -> str:
        await asyncio.sleep(seconds)
        return value

    assert await passes.together(answer("checks", 0.02), answer("statuses", 0)) == ("checks", "statuses")

    stopped: list[str] = []

    async def waits() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            stopped.append("waits")
            raise

    async def fails() -> None:
        raise RuntimeError("the code host is down")

    # Raised as itself, not in a group, so its kind reads as it would of one read alone.
    with pytest.raises(RuntimeError, match="the code host is down"):
        await passes.together(waits(), fails())
    assert stopped == ["waits"]

    # Both failed before either was stopped: the earliest named's failure is the one raised, though the later
    # failed first.
    gate = asyncio.Event()

    async def checks() -> None:
        await gate.wait()
        raise LookupError("the check runs could not be read")

    async def statuses() -> None:
        gate.set()
        raise RuntimeError("the statuses could not be read")

    with pytest.raises(LookupError, match="the check runs"):
        await passes.together(checks(), statuses())


async def test_run_raises_what_its_body_raised():
    async def fails() -> None:
        raise ValueError("bad")

    with pytest.raises(ValueError):
        await passes.run("check", fails)
    assert passes.status("check").failures == 1


def test_only_passes_starts_a_task():
    starts = re.compile(r"\basyncio\.(create_task|ensure_future)\(")
    found = {
        str(p.relative_to(SRC))
        for p in SRC.rglob("*.py")
        if p.name != "passes.py"
        and str(p.relative_to(SRC)) not in TEMPORALS
        and starts.search(p.read_text(encoding="utf-8"))
    }
    assert not found, f"start it with passes.once, passes.awaited or passes.every: {sorted(found)}"


@pytest.mark.db
async def test_work_due_once_a_day_runs_once_whatever_restarts_come_between(name):
    """The planner read the security alerts once a day by a clock in its memory, so each deploy's restart read
    them again, and filed up to ten more issues (production, 2026-12-10)."""
    assert await passes.due(name, 86400)
    assert not await passes.due(name, 86400), "a restarted planner finds it ran today"

    with db.session(autocommit=True) as conn:
        conn.execute("UPDATE planner.pass_due SET started_at = now() - interval '25 hours' WHERE name = %s", (name,))
    assert await passes.due(name, 86400), "and runs it once its day has passed"


@pytest.mark.db
async def test_of_planners_side_by_side_in_a_deploy_one_runs_the_work(name):
    answers = await asyncio.gather(*(passes.due(name, 3600) for _ in range(5)))

    assert sorted(answers) == [False, False, False, False, True]


@pytest.mark.db
async def test_a_part_when_due_runs_once_in_its_time_and_a_failed_read_is_its_own_failure(name, monkeypatch, caplog):
    runs = []

    async def body() -> str:
        runs.append(name)
        return "done"

    assert await passes.when_due(name, 3600, body) == "done"
    assert await passes.when_due(name, 3600, body) is None
    assert runs == [name] and passes.status(name).runs == 1

    def down(*_: object) -> bool:
        raise psycopg.OperationalError("the database is down")

    monkeypatch.setattr(passes, "_claim", down)
    with caplog.at_level(logging.ERROR):
        assert await passes.when_due(name, 0, body) is None
    assert runs == [name] and "the database is down" in passes.status(name).last_error
    assert any(name in r.name and "the database is down" in r.getMessage() for r in caplog.records)


def _other_copy_leads(service: str) -> psycopg.Connection:
    """A connection that holds SERVICE's lead, as the copy a deploy replaces does until it stops."""
    conn = db.session(work.Work.for_deployment("the other copy"), autocommit=True)
    assert passes.take_lead(conn, service)
    return conn


@pytest.mark.db
async def test_a_copy_started_beside_the_one_that_leads_does_its_own_work_only_once_that_one_stops(monkeypatch):
    """A deploy starts a service's next copy beside the old one, and both serve for those seconds. Work whose effects
    are shared, such as the planner's sweeps, ran in both once: it runs only in the copy that leads."""
    monkeypatch.setattr(passes, "LEAD_ASK_SECONDS", 0.02)
    service = f"test-{uuid.uuid4().hex[:8]}"
    old = _other_copy_leads(service)
    ran: list[str] = []

    async def shared() -> None:
        ran.append("shared")

    async def own() -> None:
        ran.append("own")

    passes.lead(service)
    try:
        every = passes.every("a shared pass", 0.01, shared)
        cache = passes.every("this copy's cache", 0.01, own, everywhere=True)
        behind = passes.once("shared work behind a request", shared())
        await asyncio.sleep(0.2)
        assert not passes.leads()
        assert ran and set(ran) == {"own"}, "this copy's own state stays fresh while it waits to lead"

        old.close()  # the old copy stops, and Postgres lets its lead go
        await asyncio.wait_for(passes.leading(), 2)
        await asyncio.wait_for(behind, 2)
        await asyncio.sleep(0.1)
        assert passes.leads() and "shared" in ran
        await passes.ended(every, cache)
    finally:
        await passes.resign()
    assert passes.leads(), "a process that resigned holds no bid: a test's next app may bid again"


@pytest.mark.db
async def test_a_copy_that_stops_hands_its_lead_on_and_one_that_never_bid_leads_at_once(monkeypatch):
    monkeypatch.setattr(passes, "LEAD_ASK_SECONDS", 0.02)
    service = f"test-{uuid.uuid4().hex[:8]}"
    assert passes.leads(), "a test's or a command's process never bids, and leads at once"
    passes.lead(service)
    other = db.session(work.Work.for_deployment("the next copy"), autocommit=True)
    try:
        await asyncio.wait_for(passes.leading(), 2)
        assert not passes.take_lead(other, service)
        await passes.resign()
        assert passes.take_lead(other, service), "the lead went on"
    finally:
        other.close()


@pytest.mark.db
async def test_a_copy_lets_its_lead_go_only_once_its_work_and_the_threads_it_left_have_ended(monkeypatch):
    """A sweep started behind a request, cancelled as the service stops, left a thread writing: the next copy's sweep
    of the same goal ran beside it. The lead now goes only once nothing of this copy's still runs."""
    import threading

    monkeypatch.setattr(passes, "LEAD_ASK_SECONDS", 0.02)
    service = f"test-{uuid.uuid4().hex[:8]}"
    passes.lead(service)
    writing, written = threading.Event(), threading.Event()

    def write() -> None:
        writing.set()
        time.sleep(0.3)
        written.set()

    async def sweep_behind_a_request() -> None:
        await asyncio.to_thread(write)

    other = db.session(work.Work.for_deployment("the next copy"), autocommit=True)
    try:
        await asyncio.wait_for(passes.leading(), 2)
        passes.once("sweep of one goal", sweep_behind_a_request())
        await asyncio.to_thread(writing.wait, 2)
        await passes.resign()
        assert written.is_set(), "the thread the cancelled sweep left returned before the lead went"
        assert passes.take_lead(other, service), "then the lead went on"
    finally:
        other.close()


@pytest.mark.db
async def test_a_copy_takes_over_what_the_last_one_left_before_it_leads_and_bids_once(monkeypatch):
    monkeypatch.setattr(passes, "LEAD_ASK_SECONDS", 0.02)
    service = f"test-{uuid.uuid4().hex[:8]}"
    seen: list[str] = []

    async def takeover() -> None:
        seen.append(f"took over, leading: {passes.leads()}")

    passes.lead(service, takeover)
    try:
        await asyncio.wait_for(passes.leading(), 2)
        assert seen == ["took over, leading: False"], "nothing that waits for the lead runs until the takeover ends"
        with pytest.raises(passes.SecondLead):
            passes.lead(service)
    finally:
        await passes.resign()


@pytest.mark.db
async def test_a_copy_lets_its_lead_go_only_once_its_changing_requests_have_ended(monkeypatch):
    """A request's thread runs on after the stop cuts the request short: the lead waits for it."""
    monkeypatch.setattr(passes, "LEAD_ASK_SECONDS", 0.02)
    service = f"test-{uuid.uuid4().hex[:8]}"
    passes.lead(service)
    other = db.session(work.Work.for_deployment("the next copy"), autocommit=True)
    ended: list[str] = []

    async def a_change() -> None:
        async with passes.changing():
            await asyncio.sleep(0.3)
            ended.append("change")

    try:
        await asyncio.wait_for(passes.leading(), 2)
        change = asyncio.ensure_future(a_change())
        await asyncio.sleep(0.05)
        await passes.resign()
        assert ended == ["change"], "the lead waited for the change that was running"
        assert passes.take_lead(other, service)
        await change
    finally:
        other.close()
