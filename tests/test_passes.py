"""Background work runs under meta_harness/passes.py: named, its failure recorded and logged, never lost."""

import ast
import asyncio
import functools
import itertools
import logging
import re
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterable
from pathlib import Path
from typing import Any

import psycopg
import pytest

from meta_harness import db, errors, migrations, passes, problems, work
from meta_harness.events.types import CHANGES
from meta_harness.health import event_checks

SRC = Path(__file__).resolve().parents[1] / "src" / "meta_harness"
# A workflow's tasks are Temporal's: it replays them, and a workflow may not log, keep time or hold state here.
TEMPORALS = {"run_service/workflows.py"}
# The passes that still read everything at each turn, and could be woken for what changed. This list only shrinks.
NOT_MOVED: set[str] = set()
# The passes on a timer (`passes.every`), by file and name. This list never grows: new repeating work starts with
# `passes.on`, which only events wake. Some of these stay for good. Every job that reads a tracker or GitHub keeps its
# timer, since neither sends Muxxy an event: the label watch is one, and a goal that watches a label depends on it.
# Take out a pass only once an event says each change it acts on.
ON_A_TIMER = {
    "events/following.py: CHECK_NAME",
    "events/following.py: passes.FOLLOWING",
    "health/service.py: health changes",
    "health/service.py: health decisions",
    "health/service.py: health indicators",
    "health/service.py: health release check",
    "health/service.py: health reports",
    "health/service.py: health task impact",
    "health/service.py: health traffic",
    "planner/activity_changes.py: user activity",
    "planner/pull_history.py: PR history",
    "planner/service.py: cost harvest",
    "planner/service.py: former_devs.NAME",
    "planner/service.py: label watch",
    "planner/service.py: live health",
    "planner/service.py: milestones",
    "planner/service.py: model catalog",
    "planner/service.py: needs watch",
    "planner/service.py: outside watch",
    "planner/service.py: repo health",
    "planner/service.py: repo lessons",
    "planner/service.py: shipped version",
    "planner/service.py: supervisor",
    "planner/service.py: sweep",
    "planner/service.py: tracker sign-in check",
    "planner/service.py: vm_size_plan.NAME",
    "problems.py: problem reports",
    "run_service/worker.py: run-folders",
    "scheduler/service.py: admission",
    "scheduler/service.py: server look",
    "watchdog.py: systemd watchdog",
}
WHY = "A test's pass, which no event wakes."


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
        task = passes.every("sweep", 0, turn, why=WHY)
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

    task = passes.every("paced", pace, turn, why=WHY)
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


# A pass that events wake


class Clock:
    """The passes' clock, which a test moves on: a pass's timer is due an hour after its last turn (`Turns`)."""

    def __init__(self) -> None:
        self.ahead = 0.0
        self.time = time.time

    def monotonic(self) -> float:
        return time.monotonic() + self.ahead


@pytest.fixture
def clock(monkeypatch) -> Clock:
    found = Clock()
    monkeypatch.setattr(passes, "time", found)
    return found


class Turns:
    """A pass that notes each turn's `Woken`, whose timer is due once, as it starts, unless `seconds` says sooner."""

    def __init__(
        self,
        *on: str | passes.On,
        seconds: float | Callable[[], float] = 3600,
        everywhere: bool = False,
        beside_timer: bool = False,
        per_goal: bool = False,
        apart: float | None = None,
    ) -> None:
        self.woken: list[passes.Woken] = []
        self.started: list[float] = []
        self.first = asyncio.Event()
        self.task = passes.every(
            "woken", seconds, self.turn, everywhere, on=on, beside_timer=beside_timer, per_goal=per_goal, apart=apart
        )

    async def turn(self, woken: passes.Woken) -> None:
        self.started.append(time.monotonic())
        self.woken.append(woken)
        try:
            await self.does(woken)
        finally:
            self.first.set()

    async def does(self, woken: passes.Woken) -> None:
        """What a test's own pass does in its turn."""

    async def __aenter__(self) -> "Turns":
        await self.first.wait()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await passes.ended(self.task)


def _event(event_type: str = "issue_closed", goal: str | None = "g-1", **fields) -> dict:
    """An event as the tail gives it: with its goal, or with none known."""
    return {"event_id": uuid.uuid4().hex, "event_type": event_type, "goal_id": goal, "payload": {}, **fields}


EVERYTHING = passes.Woken(everything=True)


async def test_an_event_wakes_the_pass_that_named_its_type_for_what_the_event_names():
    async with Turns("issue_closed", "base_check_ran") as pass_:
        assert pass_.woken == [EVERYTHING], "the first turn is the timer's"
        assert passes.woken_by() == {"issue_closed", "base_check_ran"}
        passes.hear(_event("goal_titled"))
        await passes.settled()
        assert len(pass_.woken) == 1, "a type it did not name wakes nothing"

        passes.hear(_event("issue_closed", task_id="t-1", payload={"ref": "o/r#1"}))
        await passes.settled()
        passes.hear(_event("base_check_ran", None, payload={"repo": "o/r"}))
        await passes.settled()
    assert pass_.woken[1:] == [
        passes.Woken(
            goals=frozenset({"g-1"}),
            tasks=frozenset({"t-1"}),
            issues=frozenset({"o/r#1"}),
            types=frozenset({"issue_closed"}),
        ),
        passes.Woken(repos=frozenset({"o/r"}), types=frozenset({"base_check_ran"})),
    ]
    shown = passes.status("woken").shown()
    assert (shown["by_timer"], shown["by_event"], shown["runs"]) == (1, 2, 3)
    assert shown["on"] == ["issue_closed", "base_check_ran"] and shown["why"] == ""
    assert passes.woken_by() == frozenset(), "a pass that ended is woken no more"


async def test_an_entry_with_a_condition_wakes_the_pass_only_for_the_events_that_meet_it():
    paid = passes.On("issue_closed", lambda event: event["payload"].get("paid") is True)
    async with Turns("base_check_ran", paid) as pass_:
        assert passes.woken_by() == {"base_check_ran", "issue_closed"}
        passes.hear(_event("issue_closed", payload={"ref": "o/r#1"}))
        await passes.settled()
        assert len(pass_.woken) == 1, "the event says nothing the pass acts on"
        passes.hear(_event("issue_closed", payload={"ref": "o/r#1", "paid": True}))
        await passes.settled()
        passes.hear(_event("base_check_ran"))
        await passes.settled()
    assert [woken.types for woken in pass_.woken[1:]] == [{"issue_closed"}, {"base_check_ran"}]
    assert passes.status("woken").shown()["on"] == ["base_check_ran", "issue_closed"], "the page names the types alone"


async def test_a_turn_says_whether_it_is_the_timers_also_when_an_event_names_nothing():
    async with Turns("config_changed") as pass_:
        passes.hear(_event("config_changed", None))
        await passes.settled()
    assert [(woken.everything, woken.by_timer) for woken in pass_.woken] == [(True, True), (True, False)]


async def test_an_event_that_names_nothing_or_a_task_whose_goal_is_not_known_means_everything():
    unnamed = _event("config_changed", None, payload={"kind": "trackers"})
    # From an event service of before this release, which gives no goal_id.
    of_old = {key: value for key, value in _event(task_id="t-1").items() if key != "goal_id"}
    of_no_goal = _event(goal=None, task_id="t-1")
    assert passes.Woken.by(unnamed).everything
    assert passes.Woken.by(of_old).everything
    assert passes.Woken.by(of_no_goal) == passes.Woken(tasks=frozenset({"t-1"}), types=frozenset({"issue_closed"}))


def test_an_event_names_the_person_who_changed_something_of_their_own_and_the_one_it_is_about():
    def people(event_type: str, actor: str | None, **payload: Any) -> frozenset[str]:
        return passes.Woken.by(_event(event_type, None, actor=actor, payload=payload)).people

    assert people("user_key_set", " Pat@Example.com ", provider="openai") == {"pat@example.com"}
    assert people("github_connected", "pat@example.com", login="pat") == {"pat@example.com"}
    # The sysadmin who changed the role waits for nothing.
    assert people("user_role_changed", "ada@example.com", email="Pat@example.com", to="muxxy_dev") == {
        "pat@example.com"
    }
    assert people("issue_closed", "pat@example.com", ref="o/r#1") == frozenset()
    key = _event("user_key_set", None, actor="pat@example.com", payload={"provider": "openai"})
    assert not passes.Woken.by(key).everything, "one new key is no reason to look at every task"


def test_what_several_events_name_together_is_told_apart_by_event():
    """A merge in one repo beside a base check in another must not reach every task in the first."""
    merge = passes.Woken.by(_event("pull_request_merged", None, task_id="t-1", payload={"repo": "o/a"}))
    check = passes.Woken.by(_event("base_check_ran", None, payload={"repo": "o/b"}))
    goal = passes.Woken.by(_event("goal_changed", "g-1", payload={"changes": {"max_usd": {"to": 5}}}))

    assert merge.apart == {merge}
    assert (merge | check | goal).apart == {merge, check, goal}
    assert (merge | check | goal).repos == {"o/a", "o/b"} and (merge | goal).fields == {"max_usd"}


async def test_ten_events_during_a_turn_make_one_more_turn():
    release, started = asyncio.Event(), asyncio.Event()

    class Slow(Turns):
        async def does(self, woken: passes.Woken) -> None:
            if not woken.everything:
                started.set()
                await release.wait()

    async with Slow("issue_closed") as pass_:
        passes.hear(_event(goal="g-first"))
        await started.wait()
        for n in range(10):
            passes.hear(_event(goal=f"g-{n}"))
        assert len(pass_.woken) == 2, "turns of one pass never overlap"
        release.set()
        await passes.settled()
    assert [len(woken.goals) for woken in pass_.woken] == [0, 1, 10]


async def test_woken_turns_start_apart_and_the_timers_turn_answers_a_wake(monkeypatch, clock):
    monkeypatch.setattr(passes, "WOKEN_APART_SECONDS", 0.1)
    async with Turns("issue_closed") as pass_:
        for _ in range(3):
            passes.hear(_event())
            await passes.settled()
    _, first, second, third = pass_.started
    # The gap is kept between the moments the pass chose to start each turn. A turn's body notes its start a few
    # microseconds later, and not the same few each time.
    assert second - first >= 0.095 and third - second >= 0.095

    # A wake held back by the gap is answered by the timer when that is due first, and makes no turn of its own.
    monkeypatch.setattr(passes, "WOKEN_APART_SECONDS", 1800.0)
    async with Turns("issue_closed") as pass_:
        passes.hear(_event())
        await passes.settled()
        passes.hear(_event(payload={"repo": "o/r"}))
        passes.hear(_event("issue_closed", None, actor="pat@example.com", payload={"email": "pat@example.com"}))
        clock.ahead = 3601
        await passes.settled()
    assert [(woken.everything, woken.by_timer) for woken in pass_.woken] == [(True, True), (False, False), (True, True)]
    # What the wake named is still said: it changed just now, and no other turn is told.
    last = pass_.woken[-1]
    assert (last.goals, last.repos, last.people) == ({"g-1"}, {"o/r"}, {"pat@example.com"})
    assert {(each.repos, each.people) for each in last.apart} == {
        (frozenset({"o/r"}), frozenset()),
        (frozenset(), frozenset({"pat@example.com"})),
    }


async def test_a_pass_may_wait_less_between_its_woken_turns_and_never_more(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(passes, "WOKEN_APART_SECONDS", 1800.0)
    async with Turns("issue_closed", apart=0.1) as pass_:
        for _ in range(2):
            passes.hear(_event())
            await passes.settled()
    _, first, second = pass_.started
    assert 0.095 <= second - first < 60, "its own wait, and none of the half hour every other pass keeps"

    monkeypatch.setattr(passes, "WOKEN_APART_SECONDS", 0.1)
    async with Turns("issue_closed", apart=1800.0) as pass_:
        for _ in range(2):
            passes.hear(_event())
            await passes.settled()
        assert len(pass_.woken) == 3, "a longer wait than every pass keeps is not taken"


async def test_steady_events_do_not_delay_the_timers_turn():
    """Each woken turn is followed by the next event, so a pass whose events moved its timer would never see it."""
    thrice = asyncio.Event()

    class Busy(Turns):
        async def does(self, woken: passes.Woken) -> None:
            if sum(turn.everything for turn in self.woken) == 3:
                thrice.set()
            passes.hear(_event())
            await asyncio.sleep(0.001)

    async with Busy("issue_closed", seconds=0.05) as pass_:
        await asyncio.wait_for(thrice.wait(), 5)
    timed = [at for at, woken in zip(pass_.started, pass_.woken, strict=True) if woken.everything]
    assert len(pass_.woken) > len(timed), "and events woke it between"
    assert all(later - earlier >= 0.05 for earlier, later in zip(timed, timed[1:], strict=False))


async def test_with_no_event_the_timers_turns_reach_the_same_state():
    """An event says when to look. The records say what to do, so a pass that hears nothing does the same, later."""
    closed, freed = {"o/r#1"}, set()

    class Frees(Turns):
        async def does(self, woken: passes.Woken) -> None:
            freed.update(closed if woken.everything else closed & woken.issues)

    async with Frees("issue_closed"):
        closed.add("o/r#2")
        passes.hear(_event(payload={"ref": "o/r#2"}))
        await passes.settled()
        assert freed == {"o/r#1", "o/r#2"}
    freed.clear()
    async with Frees("issue_closed"):
        assert freed == {"o/r#1", "o/r#2"}


async def test_a_turn_that_fails_on_an_event_is_recorded_and_the_next_event_still_wakes_the_pass(caplog):
    class Fails(Turns):
        async def does(self, woken: passes.Woken) -> None:
            if len(self.woken) == 2:
                raise RuntimeError("the tracker is down")

    async with Fails("issue_closed") as pass_:
        for _ in range(2):
            passes.hear(_event())
            await passes.settled()
    assert len(pass_.woken) == 3 and passes.status("woken").failures == 1


class Records:
    """A service's event client, whose events the test hands back as the stream does."""

    def __init__(self, monkeypatch) -> None:
        from meta_harness.events.client import EventClient

        self.sent: list[dict] = []
        self.client = EventClient("http://events.test", source="test")
        monkeypatch.setattr(self.client, "_start_sender", lambda: None)
        monkeypatch.setattr(self.client._outbox, "put_nowait", self.sent.append)

    async def record(self, goal: str = "g-1", ref: str = "o/r#1") -> None:
        # Off the loop, as a pass's own blocking work is.
        await asyncio.to_thread(self.client.emit, "issue_closed", {"ref": ref}, tags={"goal_id": goal})

    async def comes_back(self) -> None:
        """The last event recorded, as the tail gives it: with its goal."""
        sent = self.sent[-1]
        passes.hear({**sent, "goal_id": sent["tags"]["goal_id"]})
        await passes.settled()


def _stops(caplog) -> list[logging.LogRecord]:
    return [record for record in caplog.records if "woke itself" in record.getMessage()]


async def test_a_pass_that_keeps_waking_itself_is_stopped_however_many_timer_turns_come_between(
    caplog, monkeypatch, clock
):
    """A turn that changes nothing records nothing, so only a defect gets this far. Without the stop, such a pass
    would run every ten seconds for ever. One whose turns are slow has a timer turn after each few of them."""
    events = Records(monkeypatch)

    class Loops(Turns):
        async def does(self, woken: passes.Woken) -> None:
            await events.record()

    known = passes.status("woken")
    with caplog.at_level(logging.ERROR):
        async with Loops("issue_closed") as pass_:
            for n in range(12):
                if n in (2, 4):
                    clock.ahead += 3601
                await events.comes_back()
            assert (known.by_timer, known.by_event) == (3, passes.SELF_WAKES), "the sixth wake of its own is not taken"
            [stopped] = _stops(caplog)
            assert all(
                name in stopped.getMessage() for name in ("woken pass", "goal g-1", "issue o/r#1", "issue_closed")
            )
            assert problems.mark(stopped) == "defect"
            passes.hear(_event(goal="g-2"))
            await passes.settled()
            assert pass_.woken[-1].goals == {"g-2"}, "another goal still wakes it"

            clock.ahead += 3601
            passes.hear(_event(goal="g-2"))
            await passes.settled()
            assert pass_.woken[-1].by_timer
            turns = len(pass_.woken)
            await events.comes_back()
            assert len(pass_.woken) == turns and len(_stops(caplog)) == 2, "it still does it, so it stops at once"


async def test_a_pass_whose_woken_turn_records_nothing_is_never_stopped(caplog, monkeypatch, clock):
    """Each timer turn records what it changed, and the turn that wakes finds nothing more to do."""
    events = Records(monkeypatch)

    class Settles(Turns):
        async def does(self, woken: passes.Woken) -> None:
            if woken.everything:
                await events.record()

    known = passes.status("woken")
    async with Settles("issue_closed"):
        await events.comes_back()
        for turn in range(2, 11):
            clock.ahead += 3601
            passes.hear(_event(goal="g-2"))
            await passes.settled()
            await events.comes_back()
            assert (known.by_timer, known.by_event) == (turn, turn)
    assert _stops(caplog) == []


async def test_a_pass_that_records_only_events_that_do_not_wake_it_is_never_stopped(caplog, monkeypatch, clock):
    """An event of a type the pass names, which its own condition leaves out, wakes no turn, so it is no part of a
    row of the pass's own wakes."""
    events = Records(monkeypatch)

    class Quiet(Turns):
        async def does(self, woken: passes.Woken) -> None:
            await events.record(ref="o/r#2")

    with caplog.at_level(logging.ERROR):
        async with Quiet(passes.On("issue_closed", lambda event: event["payload"]["ref"] == "o/r#1")) as pass_:
            for _ in range(passes.SELF_WAKES * 2):
                await events.comes_back()
                assert len(pass_.woken) == 1
            for n in range(1, passes.SELF_WAKES * 2):
                passes.hear(_event(payload={"ref": "o/r#1"}))
                await passes.settled()
                assert len(pass_.woken) == n + 1
    assert _stops(caplog) == []


async def test_a_pace_that_got_shorter_holds_from_the_next_woken_turn(clock):
    """A label watch set from an hour to a minute looks again within the minute."""
    pace, read = [3600.0], threading.Event()

    def seconds() -> float:
        found = pace[0]
        read.set()
        return found

    known = passes.status("woken")
    async with Turns("config_changed", "issue_closed", seconds=seconds):
        # The timer is due in an hour, as the setting said when its last turn ended.
        await asyncio.to_thread(read.wait, 10)
        pace[0] = 60.0
        # The second starts only once the pace was read after the first.
        for _ in range(2):
            passes.hear(_event("config_changed"))
            await passes.settled()
        assert (known.by_timer, known.by_event) == (1, 2)
        clock.ahead = 61
        passes.hear(_event())
        await passes.settled()
        assert known.by_timer == 2, "due a minute after the setting changed"


async def test_a_turn_that_records_only_about_another_item_ends_the_row_of_the_one_it_was_woken_for(
    caplog, monkeypatch, clock
):
    """Each timer turn changes one goal, and the turn that wakes for it changes only another: a sweep that frees a
    goal which waited does that. Neither goal's row grows, however long it goes on."""
    events = Records(monkeypatch)

    class Moves(Turns):
        async def does(self, woken: passes.Woken) -> None:
            if woken.everything:
                await events.record()
            elif "g-1" in woken.goals:
                await events.record(goal="g-2", ref="o/r#2")

    known = passes.status("woken")
    async with Moves("issue_closed"):
        for turn in range(1, 2 * passes.SELF_WAKES + 1):
            # The timer turn's event wakes a turn for g-1, whose event wakes one for g-2, which records nothing.
            await events.comes_back()
            await events.comes_back()
            assert known.by_event == 2 * turn
            clock.ahead += 3601
            passes.hear(_event(goal="g-3"))
            await passes.settled()
    assert _stops(caplog) == []


async def test_a_wake_by_someone_else_ends_the_row_of_a_passs_own_wakes(caplog, monkeypatch):
    events = Records(monkeypatch)

    class Loops(Turns):
        async def does(self, woken: passes.Woken) -> None:
            await events.record()

    async with Loops("issue_closed") as pass_:
        for n in range(3 * passes.SELF_WAKES):
            if n % passes.SELF_WAKES:
                await events.comes_back()
            else:
                # Someone else's event about the same goal and issue, before its own fifth in a row.
                passes.hear(_event(payload={"ref": "o/r#1"}))
                await passes.settled()
    assert len(pass_.woken) == 1 + 3 * passes.SELF_WAKES
    assert _stops(caplog) == []


class Held(Turns):
    """A pass whose timer's turn, and whose event's turn, each run until the test lets them go."""

    def __init__(self, *on: str | passes.On, **options: Any) -> None:
        self.timing, self.woke = asyncio.Event(), asyncio.Event()
        self.timer_goes, self.event_goes = asyncio.Event(), asyncio.Event()
        self.running = {True: 0, False: 0}
        self.most = {True: 0, False: 0}
        self.stopped: list[bool] = []
        super().__init__(*on, **options)

    async def does(self, woken: passes.Woken) -> None:
        mine = woken.by_timer
        self.running[mine] += 1
        self.most[mine] = max(self.most[mine], self.running[mine])
        (self.timing if mine else self.woke).set()
        try:
            await (self.timer_goes if mine else self.event_goes).wait()
        except asyncio.CancelledError:
            self.stopped.append(mine)
            raise
        finally:
            self.running[mine] -= 1

    async def until(self, reached: Callable[[], bool]) -> None:
        """Waits until the pass reached it, and fails the test when it does not in 5 seconds."""

        async def polled() -> None:
            while not reached():
                await asyncio.sleep(0.01)

        await asyncio.wait_for(polled(), 5)

    def timers(self) -> int:
        """How many turns the timer started."""
        return sum(woken.by_timer for woken in self.woken)


async def test_an_events_turn_runs_while_the_timers_turn_does_for_a_pass_that_says_so():
    """The planner's timer's turn goes over every goal, which takes most of a minute: a goal that changed has its
    turn at once, beside it. A pass that does not say so keeps its turns one after another."""
    pass_ = Held("issue_closed", beside_timer=True)
    try:
        await asyncio.wait_for(pass_.timing.wait(), 5)
        since = passes.mark()
        passes.hear(_event(goal="g-1"))
        await asyncio.wait_for(pass_.woke.wait(), 5)
        assert pass_.running == {True: 1, False: 1}, "the event's turn runs, and the timer's turn has not ended"
        pass_.event_goes.set()
        await passes.settled(since=since)
        assert [woken.by_timer for woken in pass_.woken] == [True, False]
        assert pass_.woken[1].goals == {"g-1"}
        shown = passes.status("woken").shown()
        assert (shown["by_timer"], shown["by_event"], shown["runs"]) == (1, 1, 2)
    finally:
        await passes.ended(pass_.task)

    passes.status("woken").by_timer = 0
    one_by_one = Held("issue_closed")
    try:
        await asyncio.wait_for(one_by_one.timing.wait(), 5)
        passes.hear(_event(goal="g-1"))
        await asyncio.sleep(0.05)
        assert not one_by_one.woke.is_set(), "its event waits for the timer's turn to end"
        one_by_one.timer_goes.set()
        await asyncio.wait_for(one_by_one.woke.wait(), 5)
    finally:
        await passes.ended(one_by_one.task)


async def test_beside_each_other_two_timers_turns_never_overlap_and_neither_do_two_events_turns(monkeypatch):
    monkeypatch.setattr(passes, "WOKEN_APART_SECONDS", 0.0)
    pass_ = Held("issue_closed", seconds=0.01, beside_timer=True)
    try:
        await asyncio.wait_for(pass_.timing.wait(), 5)
        since = passes.mark()
        passes.hear(_event(goal="g-1"))
        await asyncio.wait_for(pass_.woke.wait(), 5)
        for n in range(5):
            passes.hear(_event(goal=f"g-more-{n}"))
        # Long past the timer's pace: its next turn is due only once this one has ended.
        await asyncio.sleep(0.1)
        assert [woken.by_timer for woken in pass_.woken] == [True, False]
        pass_.woke.clear()
        pass_.event_goes.set()
        await passes.settled(since=since)
        assert [len(woken.goals) for woken in pass_.woken] == [0, 1, 5], "the events that came make one more turn"
        assert pass_.running == {True: 1, False: 0}, "and the timer's first turn is still the one running"

        pass_.timing.clear()
        pass_.timer_goes.set()
        await pass_.until(lambda: pass_.timers() >= 3)
    finally:
        await passes.ended(pass_.task)
    assert pass_.most == {True: 1, False: 1}
    timed = [at for at, woken in zip(pass_.started, pass_.woken, strict=True) if woken.by_timer]
    assert all(later - earlier >= 0.01 for earlier, later in zip(timed[1:], timed[2:], strict=False))


async def test_the_timers_turn_beside_leaves_a_wake_to_the_events_turn(monkeypatch, clock):
    """A request's work is done once the turn its event woke has ended (`settled`). Beside the timer's turn that is
    the event's own turn, which is sooner: the timer's turn covers everything, and answers no wake."""
    monkeypatch.setattr(passes, "WOKEN_APART_SECONDS", 1800.0)
    pass_ = Held("issue_closed", beside_timer=True)
    try:
        await asyncio.wait_for(pass_.timing.wait(), 5)
        pass_.timer_goes.set()
        await pass_.until(lambda: not pass_.running[True])
        pass_.timer_goes.clear()
        pass_.timing.clear()
        pass_.event_goes.set()
        passes.hear(_event(goal="g-1"))
        await passes.settled()
        # Held back by the gap between woken turns, the next wake waits until the timer's turn is due too.
        pass_.woke.clear()
        passes.hear(_event(goal="g-2"))
        clock.ahead = 3601
        await asyncio.wait_for(pass_.woke.wait(), 5)
        await asyncio.wait_for(pass_.timing.wait(), 5)
        await pass_.until(lambda: not pass_.running[False])
        assert [woken.by_timer for woken in pass_.woken] == [True, False, True, False]
        assert pass_.woken[3].goals == {"g-2"}
        assert pass_.running[True] == 1, "the wake was answered while the timer's turn still runs"
        # Whoever waits for the work behind a request waits for that timer's turn too.
        settling = asyncio.ensure_future(passes.settled())
        await asyncio.sleep(0.05)
        assert not settling.done()
        pass_.timer_goes.set()
        await asyncio.wait_for(settling, 5)
    finally:
        await passes.ended(pass_.task)


async def test_beside_events_turns_the_timers_next_turn_is_due_from_when_its_last_one_ended():
    pass_ = Held("issue_closed", seconds=0.2, beside_timer=True)
    try:
        await asyncio.wait_for(pass_.timing.wait(), 5)
        # The first turn runs for longer than the pace, and the next is due a whole pace after it ended.
        await asyncio.sleep(0.3)
        pass_.timer_goes.set()
        await pass_.until(lambda: pass_.timers() >= 3)
    finally:
        await passes.ended(pass_.task)
    first, second, third = pass_.started[:3]
    assert second - first >= 0.3 + 0.2, "its pace is counted from the end of a turn, however long the turn took"
    assert third - second >= 0.2


async def test_a_pass_that_stops_stops_its_timers_turn_that_runs_beside_too():
    pass_ = Held("issue_closed", beside_timer=True)
    try:
        await asyncio.wait_for(pass_.timing.wait(), 5)
        passes.hear(_event(goal="g-1"))
        await asyncio.wait_for(pass_.woke.wait(), 5)
    finally:
        await passes.ended(pass_.task)
    assert sorted(pass_.stopped) == [False, True] and pass_.running == {True: 0, False: 0}
    assert not [task for task in passes._running if task.get_name() == "woken" and not task.done()]


async def test_what_the_timers_turn_records_beside_an_events_turn_is_no_part_of_that_turns_row(caplog, monkeypatch):
    """Each turn keeps what its own events named. The timer's turn records a change of a goal while an event's turn
    for that goal runs and records nothing: the pass does not go on waking itself, so its row ends there."""
    monkeypatch.setattr(passes, "WOKEN_APART_SECONDS", 0.0)
    events = Records(monkeypatch)
    recorded = asyncio.Event()

    class Sweeps(Held):
        async def does(self, woken: passes.Woken) -> None:
            if woken.by_timer:
                self.timing.set()
                while True:
                    await self.timer_goes.wait()
                    self.timer_goes.clear()
                    await events.record()
                    recorded.set()
            self.woke.set()
            await self.event_goes.wait()

    with caplog.at_level(logging.ERROR):
        pass_ = Sweeps("issue_closed", beside_timer=True)
        try:
            await asyncio.wait_for(pass_.timing.wait(), 5)
            since = passes.mark()
            for _ in range(2 * passes.SELF_WAKES):
                # The timer's turn records a change of g-1, which wakes a turn for g-1.
                recorded.clear()
                pass_.timer_goes.set()
                await asyncio.wait_for(recorded.wait(), 5)
                sent = events.sent[-1]
                pass_.woke.clear()
                passes.hear({**sent, "goal_id": sent["tags"]["goal_id"]})
                await asyncio.wait_for(pass_.woke.wait(), 5)
                # While that turn runs, the timer's turn records another change of g-1.
                recorded.clear()
                pass_.timer_goes.set()
                await asyncio.wait_for(recorded.wait(), 5)
                pass_.event_goes.set()
                await passes.settled(since=since)
                pass_.event_goes.clear()
        finally:
            await passes.ended(pass_.task)
    assert passes.status("woken").by_event == 2 * passes.SELF_WAKES
    assert _stops(caplog) == []


class Lines(Held):
    """A pass whose goals have a turn each. Its timer's turn ends at once, unless the test holds it (`timer_goes`). An
    event's turn runs until the test opens its line's gate: a goal's id, or "" for the events that name no goal."""

    def __init__(self, *on: str | passes.On, **options: Any) -> None:
        # The line of each event's turn, in the order the turns began, and when each began.
        self.began: list[str] = []
        self.at: list[float] = []
        self.gates: dict[str, asyncio.Event] = {}
        super().__init__(*on, per_goal=True, **options)
        self.timer_goes.set()

    def gate(self, line: str) -> asyncio.Event:
        return self.gates.setdefault(line, asyncio.Event())

    def opens(self, *lines: str) -> None:
        for line in lines:
            self.gate(line).set()

    async def does(self, woken: passes.Woken) -> None:
        if woken.by_timer:
            await super().does(woken)
            return
        [line] = woken.goals or {""}
        self.began.append(line)
        self.at.append(time.monotonic())
        self.running[False] += 1
        self.most[False] = max(self.most[False], self.running[False])
        try:
            await self.gate(line).wait()
        except asyncio.CancelledError:
            self.stopped.append(False)
            raise
        finally:
            self.running[False] -= 1


async def test_a_change_to_one_goal_has_its_turn_while_another_goals_turn_runs():
    """The planner's turn for one goal may wait most of a minute on a model. A change to another goal used to wait for
    that turn to end, and now has its own at once. Each turn is woken for its own goal's events alone."""
    pass_ = Lines("issue_closed")
    try:
        await asyncio.wait_for(pass_.first.wait(), 5)
        since = passes.mark()
        passes.hear(_event(goal="g-1", task_id="t-1"))
        await pass_.until(lambda: pass_.began == ["g-1"])
        passes.hear(_event(goal="g-2", payload={"ref": "o/r#2"}))
        await pass_.until(lambda: pass_.began == ["g-1", "g-2"])
        assert pass_.running[False] == 2, "the second goal's turn began while the first goal's still runs"

        # Whoever waits for the work behind a request waits for the turn of each goal.
        settling = asyncio.ensure_future(passes.settled(since=since))
        pass_.opens("g-2")
        await pass_.until(lambda: pass_.running[False] == 1)
        await asyncio.sleep(0.05)
        assert not settling.done()
        pass_.opens("g-1")
        await asyncio.wait_for(settling, 5)
    finally:
        await passes.ended(pass_.task)
    assert pass_.woken[1:] == [
        passes.Woken(goals=frozenset({"g-1"}), tasks=frozenset({"t-1"}), types=frozenset({"issue_closed"})),
        passes.Woken(goals=frozenset({"g-2"}), issues=frozenset({"o/r#2"}), types=frozenset({"issue_closed"})),
    ]
    shown = passes.status("woken").shown()
    assert (shown["by_timer"], shown["by_event"], shown["runs"]) == (1, 2, 3)


async def test_a_goal_has_one_woken_turn_at_a_time_and_what_came_meanwhile_makes_one_more():
    pass_ = Lines("issue_closed")
    try:
        await asyncio.wait_for(pass_.first.wait(), 5)
        since = passes.mark()
        passes.hear(_event(goal="g-1"))
        await pass_.until(lambda: pass_.began == ["g-1"])
        for n in range(5):
            passes.hear(_event(goal="g-1", task_id=f"t-{n}"))
        await asyncio.sleep(0.05)
        assert pass_.began == ["g-1"], "its next turn waits for this one to end"
        pass_.opens("g-1")
        await passes.settled(since=since)
    finally:
        await passes.ended(pass_.task)
    assert pass_.began == ["g-1", "g-1"] and pass_.most[False] == 1
    assert pass_.woken[2].goals == {"g-1"} and len(pass_.woken[2].tasks) == 5


async def test_the_gap_between_woken_turns_is_each_goals_own(monkeypatch):
    """A goal's woken turns start a while apart, so a busy goal reads its tracker a few times per minute at most. The
    gap was the whole pass's: a change to one goal waited out the seconds since another goal's turn began."""
    monkeypatch.setattr(passes, "WOKEN_APART_SECONDS", 0.2)
    pass_ = Lines("issue_closed")
    pass_.opens("g-1", "g-2")
    try:
        await asyncio.wait_for(pass_.first.wait(), 5)
        before = time.monotonic()
        passes.hear(_event(goal="g-1"))
        await passes.settled()
        passes.hear(_event(goal="g-1"))
        passes.hear(_event(goal="g-2"))
        await passes.settled()
    finally:
        await passes.ended(pass_.task)
    assert pass_.began == ["g-1", "g-2", "g-1"], "the other goal's turn did not wait for the gap"
    # The gap runs from the moment the pass chose to start the goal's first turn, which came after `before`.
    assert pass_.at[2] - before >= 0.2


async def test_no_more_than_a_few_goals_have_a_woken_turn_at_once(monkeypatch):
    """A burst of changes to many goals has its turns a few at a time, the goal that has waited longest first."""
    monkeypatch.setattr(passes, "WOKEN_AT_ONCE", 2)
    pass_ = Lines("issue_closed")
    try:
        await asyncio.wait_for(pass_.first.wait(), 5)
        since = passes.mark()
        for goal in ("g-1", "g-2", "g-3", "g-4"):
            passes.hear(_event(goal=goal))
        await pass_.until(lambda: pass_.began == ["g-1", "g-2"])
        await asyncio.sleep(0.05)
        assert pass_.began == ["g-1", "g-2"], "the rest wait for a turn to end"
        pass_.opens("g-2")
        await pass_.until(lambda: pass_.began == ["g-1", "g-2", "g-3"])
        await asyncio.sleep(0.05)
        assert pass_.began == ["g-1", "g-2", "g-3"]
        pass_.opens("g-1", "g-3", "g-4")
        await passes.settled(since=since)
    finally:
        await passes.ended(pass_.task)
    assert pass_.began == ["g-1", "g-2", "g-3", "g-4"] and pass_.most[False] == 2


async def test_the_events_that_name_no_goal_share_one_line_of_turns_beside_the_goals():
    """An event may name an issue or a repo and no goal, or nothing at all. Which goals its turn reaches is known only
    once the turn reads the records, so these wait for each other, and a goal's turn runs beside theirs."""
    pass_ = Lines("issue_closed", "base_check_ran", "config_changed")
    try:
        await asyncio.wait_for(pass_.first.wait(), 5)
        since = passes.mark()
        passes.hear(_event(goal=None, payload={"ref": "o/r#1"}))
        await pass_.until(lambda: pass_.began == [""])
        passes.hear(_event("base_check_ran", None, payload={"repo": "o/r"}))
        passes.hear(_event("config_changed", None))
        passes.hear(_event(goal="g-1"))
        await pass_.until(lambda: pass_.began == ["", "g-1"])
        await asyncio.sleep(0.05)
        assert pass_.began == ["", "g-1"], "the two that name no goal wait for the turn of the first"
        pass_.opens("", "g-1")
        await passes.settled(since=since)
    finally:
        await passes.ended(pass_.task)
    assert pass_.began == ["", "g-1", ""]
    assert pass_.woken[1] == passes.Woken(issues=frozenset({"o/r#1"}), types=frozenset({"issue_closed"}))
    last = pass_.woken[3]
    assert last.everything and not last.by_timer, "an event that names nothing asks for everything"
    assert last.repos == {"o/r"} and last.types == {"base_check_ran", "config_changed"}


async def test_each_goals_turn_runs_beside_the_timers_turn_and_a_pass_that_stops_stops_them_all():
    pass_ = Lines("issue_closed", seconds=3600)
    pass_.timer_goes.clear()
    try:
        await asyncio.wait_for(pass_.timing.wait(), 5)
        passes.hear(_event(goal="g-1"))
        passes.hear(_event(goal="g-2"))
        await pass_.until(lambda: pass_.began == ["g-1", "g-2"])
        assert pass_.running == {True: 1, False: 2}, "each goal's turn runs, and the timer's turn has not ended"
        # One more for a goal whose turn runs, which waits for it.
        passes.hear(_event(goal="g-1"))
    finally:
        await passes.ended(pass_.task)
    assert sorted(pass_.stopped) == [False, False, True] and pass_.running == {True: 0, False: 0}
    assert not [task for task in passes._running if task.get_name() == "woken" and not task.done()]
    # The wake that still waited is forgotten with the pass, so nobody waits for a turn that never comes.
    await asyncio.wait_for(passes.settled(), 5)


async def test_what_a_goals_turn_records_about_another_goal_wakes_that_goal_once_the_turn_has_ended(monkeypatch):
    """The planner's turn for a goal that was met starts the goal that waited for it, and records that goal's change
    before it has finished starting it. A turn for the second goal that began at once read it half changed, found
    nothing to do, and no later event woke it. What else comes for the second goal meanwhile waits with it, and has
    the same turn. What the timer's turn records starts the goal's turn at once: that turn comes back to every goal
    itself."""
    events = Records(monkeypatch)
    by_goal, by_timer = "o/r#2", "o/r#7"

    class Starts(Lines):
        async def does(self, woken: passes.Woken) -> None:
            if "g-1" in woken.goals:
                await events.record(goal="g-2", ref=by_goal)
            elif woken.by_timer and self.timers() > 1:
                await events.record(goal="g-2", ref=by_timer)
            await super().does(woken)

    def recorded(ref: str) -> list[dict]:
        return [sent for sent in list(events.sent) if sent["payload"]["ref"] == ref]

    def comes_back(ref: str) -> None:
        [sent] = recorded(ref)
        passes.hear({**sent, "goal_id": sent["tags"]["goal_id"]})

    # The timer's second turn records its change whenever it comes, and runs on until the test ends.
    pass_ = Starts("issue_closed", seconds=0.3)
    try:
        await asyncio.wait_for(pass_.first.wait(), 5)
        pass_.timer_goes.clear()
        passes.hear(_event(goal="g-1"))
        await pass_.until(lambda: bool(recorded(by_goal)))
        comes_back(by_goal)
        passes.hear(_event(goal="g-2", payload={"ref": "o/r#9"}))
        passes.hear(_event(goal="g-3"))
        await pass_.until(lambda: pass_.began == ["g-1", "g-3"])
        assert pass_.began == ["g-1", "g-3"], "the other goal's turn waits for the turn that recorded its change"
        pass_.opens("g-1", "g-2", "g-3")
        await pass_.until(lambda: pass_.began == ["g-1", "g-3", "g-2"])
        await pass_.until(lambda: not pass_.running[False])
        assert pass_.began == ["g-1", "g-3", "g-2"], "one turn for what the first turn recorded and what came with it"

        # What the timer's turn records starts the goal's turn beside it.
        await pass_.until(lambda: bool(recorded(by_timer)))
        comes_back(by_timer)
        await pass_.until(lambda: pass_.began == ["g-1", "g-3", "g-2", "g-2"])
        assert pass_.running[True] == 1, "while the timer's turn that recorded it still runs"
    finally:
        await passes.ended(pass_.task)


class Hands(Lines):
    """A pass whose turn for the goal g-1 hands on the goals a test names. It notes what `hand_on` said in each turn,
    and what each event's turn was woken for."""

    def __init__(self, *on: str | passes.On, others: tuple[str, ...] = (), **options: Any) -> None:
        self.others = others
        self.handed: list[bool] = []
        self.woken_for: list[passes.Woken] = []
        super().__init__(*on, **options)

    async def does(self, woken: passes.Woken) -> None:
        if woken.by_timer or "g-1" in woken.goals:
            self.handed.append(passes.hand_on(set(self.others)))
        if not woken.by_timer:
            self.woken_for.append(woken)
        await super().does(woken)


async def test_a_goals_turn_hands_on_the_other_goals_its_events_reach():
    """An event names one goal and may reach others, as a check of a repo's base branch reaches every goal in the
    repo. The planner's turn for the goal did the work of them all, so it waited for any whose own turn was in a long
    step, and the goal's next change waited with it. Each goal reached has a turn of its own."""
    pass_ = Hands("issue_closed", "base_check_ran", others=("g-2", "g-3"))
    try:
        await asyncio.wait_for(pass_.first.wait(), 5)
        since = passes.mark()
        passes.hear(_event("base_check_ran", goal="g-1", payload={"repo": "o/r"}))
        await pass_.until(lambda: pass_.began == ["g-1", "g-2", "g-3"])
        assert pass_.running[False] == 3, "each began while the turn that handed it on still runs"
        assert pass_.handed == [False, True], "the timer's turn does the work of every goal itself"
        for woken, goal in zip(pass_.woken_for[1:], ("g-2", "g-3"), strict=True):
            assert woken == passes.Woken(goals=frozenset({goal}), types=frozenset({"base_check_ran"}))

        # A goal handed on while its turn runs has one more turn, once that one ends.
        pass_.opens("g-1")
        await pass_.until(lambda: pass_.running[False] == 2)
        passes.hear(_event(goal="g-1"))
        await pass_.until(lambda: pass_.began == ["g-1", "g-2", "g-3", "g-1"])
        assert pass_.handed == [False, True, True]

        # Whoever waits for the work behind a request waits for the turns handed on too.
        waits = asyncio.ensure_future(passes.settled(since=since))
        await asyncio.sleep(0.05)
        assert not waits.done()
        pass_.opens("g-2", "g-3")
        await asyncio.wait_for(waits, 5)
        assert pass_.began == ["g-1", "g-2", "g-3", "g-1", "g-2", "g-3"]
    finally:
        await passes.ended(pass_.task)


async def test_only_an_events_turn_of_a_pass_whose_goals_have_a_turn_each_hands_on():
    """`hand_on` says no to any other code, which then does the work for those goals itself."""
    assert passes.hand_on({"g-2"}) is False, "outside any turn"
    handed: list[bool] = []

    class Asks(Turns):
        async def does(self, woken: passes.Woken) -> None:
            handed.append(passes.hand_on({"g-2"}))

    async with Asks("issue_closed", beside_timer=True) as pass_:
        passes.hear(_event(goal="g-1"))
        await passes.settled()
        assert handed == [False, False], "the timer's turn, and an event's turn of a pass with one line"
        assert [woken.goals for woken in pass_.woken] == [frozenset(), {"g-1"}], "and nothing was woken for the goal"


async def test_what_a_running_turn_records_about_a_goal_is_not_taken_by_that_goals_turn_as_it_begins(monkeypatch):
    """A goal's turn is chosen, and begins a moment later. An event that another running turn recorded about the goal
    in that moment went into the wake the new turn then took, so the turn began beside the one that recorded it and
    no later turn came. The wake is taken as the goal is chosen, and the event waits for the next turn."""
    events = Records(monkeypatch)
    pass_ = Lines("issue_closed")
    try:
        await asyncio.wait_for(pass_.first.wait(), 5)
        [wakes] = [wakes for wakes in passes._waking if wakes.name == "woken"]
        chosen = wakes.next_up

        def then_recorded(*args: Any) -> Any:
            """The pass chooses g-2, and the event g-1's turn recorded about g-2 arrives before g-2's turn begins."""
            starts = chosen(*args)
            if any(line == "g-2" for line, _ in starts[0]) and events.sent:
                sent = events.sent.pop()
                passes.hear({**sent, "goal_id": sent["tags"]["goal_id"]})
            return starts

        monkeypatch.setattr(wakes, "next_up", then_recorded)
        original = pass_.does

        async def does(woken: passes.Woken) -> None:
            if "g-1" in woken.goals:
                await events.record(goal="g-2", ref="o/r#2")
            await original(woken)

        monkeypatch.setattr(pass_, "does", does)
        passes.hear(_event(goal="g-1"))
        await pass_.until(lambda: pass_.began == ["g-1"] and bool(events.sent))
        passes.hear(_event(goal="g-2", payload={"ref": "o/r#3"}))
        await pass_.until(lambda: pass_.began == ["g-1", "g-2"])
        pass_.opens("g-2")
        await asyncio.sleep(0.05)
        assert pass_.began == ["g-1", "g-2"], "what g-1's turn recorded waits for that turn to end"
        pass_.opens("g-1")
        await pass_.until(lambda: pass_.began == ["g-1", "g-2", "g-2"])
        await passes.settled()
    finally:
        await passes.ended(pass_.task)


async def test_a_goal_whose_turn_keeps_waking_itself_is_stopped_and_the_other_goals_are_not(caplog, monkeypatch):
    """A pass whose turn for one goal records an event about that goal each time would run for ever. Its wakes of
    itself for that goal stop, as when goals shared its turns, and another goal's turn still starts at once."""
    events = Records(monkeypatch)

    class Loops(Lines):
        async def does(self, woken: passes.Woken) -> None:
            if "g-1" in woken.goals:
                await events.record()
            await super().does(woken)

    with caplog.at_level(logging.ERROR):
        pass_ = Loops("issue_closed")
        pass_.opens("g-1", "g-2")
        try:
            await asyncio.wait_for(pass_.first.wait(), 5)
            passes.hear(_event(goal="g-1", payload={"ref": "o/r#1"}))
            await passes.settled()
            for _ in range(2 * passes.SELF_WAKES):
                await events.comes_back()
            assert pass_.began == ["g-1"] * (1 + passes.SELF_WAKES), "its next wake of its own is not taken"
            [stopped] = _stops(caplog)
            assert "goal g-1" in stopped.getMessage()
            passes.hear(_event(goal="g-2"))
            await passes.settled()
            assert pass_.began[-1] == "g-2"
        finally:
            await passes.ended(pass_.task)


async def test_a_line_that_no_longer_holds_its_goals_next_turn_back_is_forgotten():
    """A goal's id is kept only while the gap since its last turn holds its next one back: the planner runs for
    weeks, and goals come and go."""
    pass_ = Lines("issue_closed")
    try:
        await asyncio.wait_for(pass_.first.wait(), 5)
        for n in range(20):
            pass_.opens(f"g-{n}")
            passes.hear(_event(goal=f"g-{n}"))
        await passes.settled()
        pass_.opens("g-last")
        passes.hear(_event(goal="g-last"))
        await passes.settled()
        [wakes] = [wakes for wakes in passes._waking if wakes.name == "woken"]
        assert set(wakes._woken_at) <= {"g-last"} and not wakes._pending
    finally:
        await passes.ended(pass_.task)
    assert len(pass_.began) == 21


async def test_a_copy_that_does_not_lead_is_not_woken_and_its_first_turn_once_it_leads_is_the_timers(monkeypatch):
    lead = passes._Lead("a test", None)
    monkeypatch.setattr(passes, "_lead", lead)
    pass_ = Turns("issue_closed")
    async with Turns("issue_closed", everywhere=True) as own:
        passes.hear(_event())
        await passes.settled()
        assert pass_.woken == [] and len(own.woken) == 2, "work on this copy's own state is woken in every copy"

        lead.taken, _ = 1, lead.now.set()
        async with pass_:
            assert pass_.woken == [EVERYTHING]
            # The lead is lost, and taken again: what came between was the other copy's.
            lead.now.clear()
            passes.hear(_event())
            await passes.settled()
            assert len(pass_.woken) == 1
            lead.taken, _ = 2, lead.now.set()
            passes.hear(_event())
            await passes.settled()
            assert [woken.by_timer for woken in pass_.woken] == [True, True], (
                "the first turn of each lead looks at everything"
            )


async def test_a_pass_that_says_neither_what_wakes_it_nor_why_no_event_can_or_both_is_refused_by_name():
    async def turn() -> None:
        return None

    for given in ({}, {"on": ("issue_closed",), "why": WHY}, {"on": (), "why": ""}):
        with pytest.raises(passes.WakesNotSaid, match="The harvest pass says") as raised:
            passes.every("harvest", 60, turn, **given)  # type: ignore[call-overload]
        assert isinstance(raised.value, errors.Fault)


class Listens(Turns):
    """A pass with no timer (`passes.on`) that notes each turn's `Woken`, and when it started on the passes' clock."""

    def __init__(self, *on: str | passes.On, **said: Any) -> None:
        self.woken: list[passes.Woken] = []
        self.started: list[float] = []
        self.first = asyncio.Event()
        # Set as it looks at everything, for a test that waits for the next such turn.
        self.looked = asyncio.Event()
        self.task = passes.on("woken", self.turn, on=on, **said)

    async def turn(self, woken: passes.Woken) -> None:
        self.started.append(passes.time.monotonic())
        self.woken.append(woken)
        if woken.by_timer:
            self.looked.set()
        try:
            await self.does(woken)
        finally:
            self.first.set()

    @property
    def gaps(self) -> list[int]:
        """The whole seconds from each turn to the next."""
        return [round(later - sooner) for sooner, later in itertools.pairwise(self.started)]


class Waits:
    """Each wait of the passes that events wake. One that has an end moves the clock on to it and takes no time, and
    one that has none lasts until something stirs the pass."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, clock: Clock) -> None:
        self.asked: list[float | None] = []
        # Set while the one pass of the test waits for something to stir it.
        self.parked = asyncio.Event()
        stirred = passes._Wakes.stirred

        async def waits(wakes: passes._Wakes, seconds: float | None) -> None:
            self.asked.append(seconds)
            if seconds is not None:
                clock.ahead += seconds
                await asyncio.sleep(0)
                return
            self.parked.set()
            await stirred(wakes, None)
            self.parked.clear()

        monkeypatch.setattr(passes._Wakes, "stirred", waits)


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch, clock: Clock) -> Waits:
    return Waits(monkeypatch, clock)


@pytest.fixture
async def followed() -> AsyncIterator[None]:
    """This process hears events, as a service's does."""

    async def follows() -> None:
        return None

    task = passes.every(passes.FOLLOWING, 3600, follows, everywhere=True, why=WHY)
    yield
    await passes.ended(task)


@pytest.mark.usefixtures("followed")
async def test_a_pass_with_no_timer_looks_at_everything_as_it_starts_and_then_only_events_wake_it(
    waits: Waits, clock: Clock
) -> None:
    async with Listens("issue_closed") as pass_:
        await waits.parked.wait()
        # However long it waits, and whatever else looks at the clock, no turn is due.
        for _ in range(3):
            clock.ahead += 400 * 86400
            waits.parked.clear()
            passes._waking[-1].stir()
            await waits.parked.wait()
        assert pass_.woken == [EVERYTHING] and waits.asked == [None] * 4
        passes.hear(_event("issue_opened"))
        passes.hear(_event())
        await passes.settled()
        assert pass_.woken[1:] == [passes.Woken.by(_event())]
    # The Health page lists it with what wakes it, like a pass on a timer.
    [listed] = [one for one in event_checks._passes() if one["on"]]
    assert listed["last_ran"] and not listed["last_error"]
    known = tuple(listed[name] for name in ("name", "on", "why", "by_timer", "by_event"))
    assert known == ("woken", ["issue_closed"], "", 1, 1)


@pytest.mark.usefixtures("followed")
async def test_a_pass_with_no_timer_looks_at_everything_when_what_it_waits_for_falls_due(
    monkeypatch, waits: Waits
) -> None:
    """It is asked after each turn, an event's too. None wakes nothing, and what is due already waits the least time
    between two turns, so a job that leaves it undone does not run without a pause."""
    monkeypatch.setattr(passes, "WOKEN_APART_SECONDS", 10.0)
    left: list[float | None] = [600.0, 0.0, None, 60.0, None]
    async with Listens("issue_closed", wait=lambda: left.pop(0)) as pass_:
        await waits.parked.wait()
        assert pass_.woken == [EVERYTHING] * 3 and pass_.gaps == [600, 10]
        pass_.looked.clear()
        passes.hear(_event())
        await passes.settled()
        await pass_.looked.wait()
        await waits.parked.wait()
        assert [woken.by_timer for woken in pass_.woken] == [True, True, True, False, True]
        assert pass_.gaps[-1] == 60 and left == []


class Fails(Listens):
    """A pass whose first turns fail, this many, each as a whole or in one part of it."""

    def __init__(self, times: int, in_a_part: bool = False, **said: Any) -> None:
        self.left, self.in_a_part = times, in_a_part
        self.worked = asyncio.Event()
        super().__init__("issue_closed", **said)

    async def does(self, woken: passes.Woken) -> None:
        async def fails() -> None:
            raise RuntimeError("the tracker is down")

        if self.left == 0:
            self.worked.set()
            return
        self.left -= 1
        await (passes.part("a part", fails) if self.in_a_part else fails())


@pytest.mark.usefixtures("followed")
@pytest.mark.parametrize("beside_timer", [False, True])
@pytest.mark.parametrize("in_a_part", [False, True])
async def test_a_pass_with_no_timer_makes_up_for_a_failed_turn_after_a_wait_that_grows_and_starts_over(
    waits: Waits, in_a_part: bool, beside_timer: bool
) -> None:
    async with Fails(8, in_a_part, beside_timer=beside_timer) as pass_:
        await pass_.worked.wait()
        assert pass_.woken == [EVERYTHING] * 9
        assert pass_.gaps == [30, 60, 120, 240, 480, 900, 900, 900]
        assert passes.status("a part" if in_a_part else "woken").failures == 8
        # The look that worked starts the wait over, also for a turn an event woke.
        pass_.left = 1
        pass_.worked.clear()
        passes.hear(_event())
        await pass_.worked.wait()
        assert [woken.by_timer for woken in pass_.woken[-2:]] == [False, True] and pass_.gaps[-1] == 30


@pytest.mark.usefixtures("followed")
async def test_neither_later_failures_nor_a_turn_that_works_put_off_the_look_a_failed_turn_waits_for(
    clock: Clock,
) -> None:
    async with Fails(0) as pass_:
        for left, goal in ((1, "g-1"), (1, "g-2"), (0, "g-3")):
            pass_.left = left
            passes.hear(_event(goal=goal))
            await passes.settled()
            clock.ahead += 10
        assert [woken.by_timer for woken in pass_.woken] == [True, False, False, False]
        pass_.looked.clear()
        passes._waking[-1].stir()
        await pass_.looked.wait()
        assert pass_.started[-1] - pass_.started[1] == pytest.approx(30, abs=2)


@pytest.mark.usefixtures("followed")
async def test_work_a_turn_left_behind_that_fails_later_counts_for_a_pass_with_no_timer(waits: Waits) -> None:
    fails = asyncio.Event()

    class Leaves(Listens):
        async def does(self, woken: passes.Woken) -> None:
            async def behind() -> None:
                await fails.wait()
                raise RuntimeError("the tracker is down")

            if len(self.woken) == 1:
                passes.once("left behind", behind())

    async with Leaves("issue_closed") as pass_:
        await waits.parked.wait()
        assert pass_.woken == [EVERYTHING]
        pass_.looked.clear()
        fails.set()
        await pass_.looked.wait()
    assert pass_.gaps == [30]


@pytest.mark.usefixtures("followed")
async def test_a_pass_with_no_timer_looks_at_everything_each_time_its_copy_takes_the_lead(
    monkeypatch, waits: Waits
) -> None:
    lead = passes._Lead("a test", None)
    monkeypatch.setattr(passes, "_lead", lead)
    pass_ = Listens("issue_closed")
    passes.hear(_event())
    await passes.settled()
    assert pass_.woken == []
    passes._take_up(lead)
    async with pass_:
        await waits.parked.wait()
        assert pass_.woken == [EVERYTHING]
        # The lead is lost while it waits, and taken again with no event since: what came between was the other copy's.
        lead.now.clear()
        passes.hear(_event())
        await passes.settled()
        pass_.looked.clear()
        passes._take_up(lead)
        await pass_.looked.wait()
        assert pass_.woken == [EVERYTHING] * 2


@pytest.mark.usefixtures("followed")
async def test_a_pass_with_no_timer_that_keeps_waking_itself_is_heard_again_after_a_wait_that_grows(
    caplog, monkeypatch, waits: Waits
) -> None:
    """The stop ends with a look at everything. With no timer, the pass would be deaf to the item for good."""
    events = Records(monkeypatch)

    class Loops(Listens):
        recording = True

        async def does(self, woken: passes.Woken) -> None:
            if self.recording:
                await events.record()

    with caplog.at_level(logging.ERROR):
        async with Loops("issue_closed") as pass_:
            for stops in (1, 2, 3):
                while len(_stops(caplog)) < stops:
                    pass_.looked.clear()
                    await events.comes_back()
                await pass_.looked.wait()
                assert pass_.woken[-1] == EVERYTHING and pass_.gaps[-1] == 30 * 2 ** (stops - 1)
            assert len(pass_.woken) == 1 + passes.SELF_WAKES + 3, "each later stop comes at its first wake of itself"
            pass_.recording = False
            await waits.parked.wait()
            passes.hear(_event(ref="o/r#1"))
            await passes.settled()
            assert pass_.woken[-1].goals == {"g-1"}, "an event for the item wakes it again"


@pytest.mark.usefixtures("followed")
async def test_a_pass_with_no_timer_looks_at_everything_again_once_the_service_first_hears_the_log() -> None:
    """The event service may restart in the same deploy. What is recorded after the pass's first look, and before the
    follower's first connection, no connection sends."""
    async with Listens("issue_closed") as pass_:
        pass_.looked.clear()
        passes.log_heard()
        await pass_.looked.wait()
        assert pass_.woken == [EVERYTHING] * 2


async def test_a_pass_that_only_events_wake_is_refused_with_no_events_and_where_nothing_hears_them() -> None:
    async def turn(woken: passes.Woken) -> None:
        return None

    with pytest.raises(passes.WakesNotSaid, match="The harvest pass names no event"):
        passes.on("harvest", turn, on=())
    with pytest.raises(passes.NotFollowed, match="nothing would wake the harvest pass") as raised:
        passes.on("harvest", turn, on=("issue_closed",))
    assert isinstance(raised.value, errors.Fault) and "following.start" in str(raised.value)


def _calls(files: Iterable[tuple[str, str]], start: str) -> dict[str, ast.Call]:
    """Each call in these files, a name and a text each, that starts a repeating pass so, by its file and the pass's
    name."""
    found = {}
    for file, text in files:
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call) and ast.unparse(node.func) == start:
                name = node.args[0].value if isinstance(node.args[0], ast.Constant) else ast.unparse(node.args[0])
                found[f"{file}: {name}"] = node
    return found


@functools.cache
def _started(start: str = "passes.every") -> dict[str, ast.Call]:
    """Each such call in src/."""
    return _calls(((str(p.relative_to(SRC)), p.read_text(encoding="utf-8")) for p in sorted(SRC.rglob("*.py"))), start)


def _given(call: ast.Call) -> dict[str, ast.expr]:
    """What a call says by keyword."""
    return {k.arg: k.value for k in call.keywords if k.arg}


def _types(on: ast.expr) -> set[str]:
    """The event types a pass's `on` names, whether alone or with a condition (`passes.On`)."""
    assert isinstance(on, ast.Tuple), ast.unparse(on)
    named = [entry.args[0] if isinstance(entry, ast.Call) else entry for entry in on.elts]
    return {ast.literal_eval(entry) for entry in named}


def test_every_pass_says_what_wakes_it_or_why_no_event_can():
    started = _started()
    assert len(started) > 10, "the scan finds the passes"
    unsaid = [place for place, call in started.items() if len({"on", "why"} & _given(call).keys()) != 1]
    assert not unsaid, f"give each passes.every the events that wake it (on), or why no event can (why): {unsaid}"
    listening = _started("passes.on")
    assert "health/service.py: health permissions" in listening, "the scan finds the passes that only events wake"
    for place, call in (started | listening).items():
        if "on" in (given := _given(call)):
            unknown = _types(given["on"]) - CHANGES.keys()
            assert not unknown, f"{place} is woken by event types that do not exist: {sorted(unknown)}"


def test_the_passes_that_read_everything_at_each_turn_are_the_listed_ones():
    reads_everything = {
        place.rsplit(": ", 1)[1]
        for place, call in _started().items()
        if "why" in (given := _given(call)) and ast.literal_eval(given["why"]).startswith("It reads every ")
    }
    assert reads_everything == NOT_MOVED, "wake a new pass for what changed (on); drop one that moved from NOT_MOVED"


def _new_timers(started: Iterable[str]) -> list[str]:
    return sorted(set(started) - ON_A_TIMER)


def test_every_pass_on_a_timer_is_on_the_list_that_never_grows():
    started = _started().keys()
    added = _new_timers(started)
    assert not added, f"start it with passes.on, so it runs when something changed and not by the clock: {added}"
    assert not sorted(ON_A_TIMER - started), "take what no longer runs on a timer out of ON_A_TIMER"


def test_a_pass_on_a_timer_that_is_not_on_the_list_is_found():
    text = """
passes.every("needs watch", 30, turn, why="No event says so.")
passes.on("harvest", turn, on=("run_finished",))
started = [passes.every(NAME, pace, turn, on=("run_finished",))]
"""
    found = _calls([("planner/service.py", text), ("costs/new.py", text)], "passes.every")
    assert _new_timers(found) == ["costs/new.py: NAME", "costs/new.py: needs watch", "planner/service.py: NAME"]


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
        every = passes.every("a shared pass", 0.01, shared, why=WHY)
        cache = passes.every("this copy's cache", 0.01, own, everywhere=True, why=WHY)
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
