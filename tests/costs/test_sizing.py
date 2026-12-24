"""How many task sandboxes the work needs, and how many added servers that takes: the rule over each minute's demand,
the planner's pass that keeps what it finds, and the event it sends when that changes."""

import asyncio
import threading
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pytest

from meta_harness import db, fallback, migrations
from meta_harness.costs import added, autoscale, fleet, machine, sizing
from meta_harness.events import types

RULE = sizing.Rule(minutes=10, repeat_days=2, days=28)
TODAY = date(2026, 12, 10)
NOW = datetime(2026, 12, 10, 18, tzinfo=UTC)
# Production's main server.
MAIN = machine.Size("e2-highmem-16", 12)
# A new server holds 7 task sandboxes, and the limit holds five of them.
KIND = added.Kind("e2-highmem-8", 7, Decimal("278.82"))
BUDGET = added.Budget(Decimal(1500), KIND, {KIND.machine_type: KIND})


def _run(minutes: int, alive: int, waiting: int = 0, at: int = 0) -> list[sizing.Minute]:
    return [sizing.Minute(at + n, alive, waiting) for n in range(minutes)]


# The rule, with no database.


def test_a_level_counts_once_it_holds_for_ten_minutes_in_a_row():
    assert sizing.held_level(_run(9, 14), 10) is None
    level = sizing.held_level(_run(10, 14), 10)
    assert level is not None and level.wanted == 14
    # A burst inside a longer run counts at the lowest minute of the ten it is in.
    burst = [*_run(10, 4), *_run(9, 20, at=10), *_run(10, 6, at=19)]
    level = sizing.held_level(burst, 10)
    assert level is not None and level.wanted == 6


def test_a_minute_with_no_row_ends_the_run():
    split = [*_run(5, 14), *_run(5, 14, at=6)]
    assert sizing.held_level(split, 10) is None
    assert sizing.held_level(split, 5) is not None


def test_a_days_level_keeps_the_two_parts_of_its_lowest_minute():
    minutes = [*_run(5, 12, 4), *_run(1, 12, 2, at=5), *_run(5, 12, 6, at=6)]
    level = sizing.held_level(minutes, 10)
    assert level is not None and (level.alive, level.waiting) == (12, 2)


def _days(*demands: int | None) -> list[sizing.Day]:
    """The last days, today the last. None for a day with no record."""
    first = TODAY - timedelta(days=len(demands) - 1)
    return [
        sizing.Day(first + timedelta(days=n), recorded=demand is not None, alive=demand or 0)
        for n, demand in enumerate(demands)
    ]


def test_the_level_two_days_reached_is_the_one_needed():
    days = _days(*[9] * 20, 14, *[9] * 5, 14, 3)
    needed, came_from = sizing.slots_needed(days, 2)
    assert needed == 14 and [day.day for day in came_from] == [date(2026, 12, 3), date(2026, 12, 9)]


def test_one_busy_day_counts_only_when_one_day_is_enough():
    days = _days(*[9] * 26, 33, 9)
    assert sizing.slots_needed(days, 2)[0] == 9 and sizing.slots_needed(days, 1)[0] == 33


def test_one_burst_over_two_days_next_to_each_other_counts_once():
    # Production's burst of Dec 4, by days that cut it in two: 33, then 28.
    days = _days(*[9] * 10, 33, 28, *[9] * 16)
    needed, came_from = sizing.slots_needed(days, 2)
    assert needed == 9
    assert len(sizing.counted(days, 10)) == 1
    assert 33 in [day.demand for day in came_from], "the busiest of the days that count come first"
    # With no demand but the burst's, no level counts on two days.
    assert sizing.slots_needed(_days(0, 33, 28, 0), 2) == (0, [])
    assert sizing.slots_needed(days, 1)[0] == 33


def test_two_days_with_one_between_them_count_twice_and_three_in_a_row_count_as_two():
    apart = _days(*[9] * 20, 14, 9, 14, *[9] * 5)
    needed, came_from = sizing.slots_needed(apart, 2)
    assert needed == 14
    assert [day.day for day in came_from] == [apart[20].day, apart[22].day]

    in_a_row = _days(*[9] * 20, 14, 14, 14, *[9] * 5)
    needed, came_from = sizing.slots_needed(in_a_row, 2)
    assert needed == 14 and [day.day for day in came_from] == [in_a_row[20].day, in_a_row[22].day]
    assert sizing.slots_needed(in_a_row, 3)[0] == 9
    # A day with no record joins no days: the burst may have ended before it.
    assert sizing.slots_needed(_days(14, None, 14), 2)[0] == 14


def test_a_stretch_of_days_counts_as_half_of_them_rounded_up():
    for length in range(1, 8):
        assert len(sizing.counted(_days(0, *[5] * length, 0), 5)) == (length + 1) // 2


def test_fewer_days_of_demand_than_the_rule_asks_for_need_no_slot():
    assert sizing.slots_needed(_days(0, 0, 14), 2) == (0, [])
    assert sizing.slots_needed(_days(None, None, 14), 2) == (0, [])


@pytest.mark.parametrize(
    ("level", "slots"), [(0, 0), (3, 4), (4, 5), (10, 12), (11, 13), (20, 23), (24, 28), (25, 29), (100, 115)]
)
def test_the_spare_is_rounded_up_to_a_whole_sandbox(level, slots):
    assert sizing.with_spare(level, 15) == slots
    assert sizing.with_spare(level, 0) == level


# With the database.


@pytest.fixture(scope="module")
def migrated():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture
def conn(migrated, monkeypatch):
    monkeypatch.setattr(sizing, "rule", lambda: RULE)
    monkeypatch.setattr(added, "budget", lambda: BUDGET)
    tables = ("scheduler.demand_minute", "scheduler.server", "costs.size_plan", "costs.machine_size", "costs.size_ask")
    with db.connect(autocommit=True) as conn:
        for table in tables:
            conn.execute(f"DELETE FROM {table}")
        yield conn
        for table in tables:
            conn.execute(f"DELETE FROM {table}")


class Events:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []

    def emit(self, event_type: str, payload: dict[str, Any], **fields: Any) -> str:
        self.sent.append((event_type, payload))
        return "e"


def record(
    conn: Any, day: date, alive: int, waiting: int = 0, minutes: int = 10, slots: int = 12, by_sandbox: bool = True
) -> None:
    """Records some minutes in a row of a day's demand, from 14:00 UTC."""
    start = datetime.combine(day, time(14), UTC)
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO scheduler.demand_minute (minute, alive, waiting, in_flight, slots, by_sandbox) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            [
                (start + timedelta(minutes=n), alive, waiting, alive + waiting, slots, by_sandbox)
                for n in range(minutes)
            ],
        )


def _turn(events: Events) -> sizing.Plan | None:
    return asyncio.run(autoscale.turn(events))


def _runs(conn: Any, size: machine.Size, at: datetime = NOW - timedelta(days=40)) -> None:
    machine.write(conn, size, at, machine.last(conn), "x")


def _plan(conn: Any, by: sizing.Rule = RULE, now: datetime = NOW) -> sizing.Plan | None:
    """What the demand calls for, with the servers there are now."""
    there = fleet.read(conn, now)
    assert there is not None
    return sizing.work_out(conn, there, by)


@pytest.mark.db
def test_only_the_minutes_whose_slots_were_sandboxes_are_read(conn):
    record(conn, TODAY - timedelta(days=2), 14, by_sandbox=False)
    record(conn, TODAY - timedelta(days=1), 12, 2, minutes=11)
    record(conn, TODAY, 5, minutes=3)
    days = sizing.read_days(conn, RULE, TODAY)

    assert len(days) == 28 and days[-1].day == TODAY and days[0].day == TODAY - timedelta(days=27)
    before, yesterday, today = days[-3:]
    assert not before.recorded and before.demand == 0 and before.slots == 12, "a task in flight is no sandbox"
    assert (yesterday.recorded, yesterday.alive, yesterday.waiting) == (True, 12, 2)
    assert yesterday.waited_minutes == 11
    assert today.recorded and today.demand == 0, "three minutes are no level"


@pytest.mark.db
def test_the_days_end_yesterday_until_today_has_its_first_minute(conn):
    for n in range(1, 29):
        record(conn, TODAY - timedelta(days=n), 3)
    days = sizing.read_days(conn, RULE, TODAY)
    assert days[-1].day == TODAY - timedelta(days=1) and len(days) == 28
    assert all(day.recorded for day in days)
    record(conn, TODAY, 0, minutes=1)
    assert sizing.read_days(conn, RULE, TODAY)[-1].day == TODAY


@pytest.mark.db
def test_the_pass_keeps_the_plan_and_sends_its_event_once_per_change(conn, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return NOW

    monkeypatch.setattr(autoscale, "datetime", Clock)
    events = Events()
    assert _turn(events) is None and events.sent == [], "with no day recorded there is no plan"
    assert sizing.kept(conn) is None

    _runs(conn, MAIN)
    record(conn, TODAY - timedelta(days=6), 12, 2)
    record(conn, TODAY, 14)
    plan = _turn(events)
    assert plan is not None and sizing.kept(conn) == plan
    assert (plan.slots_needed, plan.days_recorded, plan.days_read) == (14, 2, 28)
    assert (plan.machine_type, plan.servers_wanted, plan.servers_allowed) == ("e2-highmem-16", 1, 5)
    [(name, payload)] = events.sent
    assert name == "vm_size_planned" and payload == {
        "slots_needed": 14,
        "days": [{"day": "2026-12-04", "demand": 14}, {"day": "2026-12-10", "demand": 14}],
        "days_read": 28,
        "days_recorded": 2,
        "minutes": 10,
        "repeat_days": 2,
        # The main server's machine type, which stays, and what the servers hold: nothing is asked for.
        "machine_type": "e2-highmem-16",
        "slots": 12,
        "from_machine_type": "e2-highmem-16",
        "from_slots": 12,
        "waits": "off_more",
    }
    [schema] = [t.json_schema for t in types.REGISTRY if t.name == "vm_size_planned"]
    assert set(payload) == set(schema["properties"])

    # As many servers and task sandboxes needed: the row is kept again, and nothing is told.
    record(conn, TODAY - timedelta(days=3), 2)
    again = _turn(events)
    assert again is not None and again.days_recorded == 3 and len(events.sent) == 1

    # The demand falls to what the main server holds.
    conn.execute("DELETE FROM scheduler.demand_minute WHERE alive > 2")
    record(conn, TODAY, 3)
    later = _turn(events)
    assert later is not None and later.servers_wanted == 0
    assert events.sent[-1][1]["waits"] == "" and len(events.sent) == 2


@pytest.mark.db
@pytest.mark.parametrize(
    ("level", "wanted"),
    # The main server holds 12, and each one more 7. The spare is 15%.
    [(3, 0), (10, 0), (11, 1), (16, 1), (17, 2), (22, 2), (23, 3), (40, 5), (60, 9)],
)
def test_as_many_servers_are_wanted_as_hold_the_level_and_its_spare(conn, level, wanted):
    _runs(conn, MAIN)
    for n in range(2, 28, 2):
        record(conn, TODAY - timedelta(days=n), level)
    plan = _plan(conn, sizing.Rule(10, 2, 28, spare_percent=15))
    assert plan is not None and plan.servers_wanted == wanted
    assert plan.slots_needed == level, "the level of demand, with no spare in it"
    assert plan.slots_with_spare == sizing.with_spare(level, 15) and plan.days_above == 0
    # The limit is no part of what the work needs. It is said beside it.
    assert plan.servers_allowed == 5


@pytest.mark.db
def test_with_no_machine_type_for_a_new_server_the_plan_says_no_number(conn, monkeypatch):
    monkeypatch.setattr(added, "budget", lambda: added.Budget(Decimal(1500), None, {}))
    _runs(conn, MAIN)
    for n in (0, 6):
        record(conn, TODAY - timedelta(days=n), 14)
    plan = _plan(conn)
    assert plan is not None and (plan.slots_needed, plan.servers_wanted) == (14, None)


@pytest.mark.db
def test_the_plan_keeps_its_spare_and_every_reader_gives_it(conn):
    _runs(conn, MAIN)
    for n in (0, 6):
        record(conn, TODAY - timedelta(days=n), 11)
    by = sizing.Rule(10, 2, 28, spare_percent=15)
    plan = _plan(conn, by)
    sizing.keep(conn, plan)
    assert plan is not None and plan.spare_percent == 15 and sizing.kept(conn) == plan
    readers = (sizing.served(conn), sizing.demand(conn, by, sizing.read_days(conn, by, TODAY)))
    for given in readers:
        assert given is not None
        assert (given["slots_needed"], given["spare_percent"], given["slots_with_spare"]) == (11, 15, 13)


@pytest.mark.db
def test_a_plan_kept_by_the_code_before_the_spare_has_none(conn):
    conn.execute(
        "INSERT INTO costs.size_plan (machine_type, slots_needed, days, days_above, counted_above, days_read, "
        "days_recorded, minutes, repeat_days, worked_out_at) VALUES ('e2-highmem-16', 11, '[]', 0, 0, 28, 28, 10, 2, now())"
    )
    plan = sizing.kept(conn)
    assert plan is not None and (plan.spare_percent, plan.slots_with_spare) == (0, 11)


@pytest.mark.db
def test_a_change_of_the_spare_alone_is_told(conn, monkeypatch):
    """The page's sentence says the spare, so it must read the plan again, though the servers wanted are the same."""
    today = datetime.now(UTC).date()
    _runs(conn, MAIN)
    for n in range(28):
        record(conn, today - timedelta(days=n), 6)
    events = Events()
    for percent in (0, 15, 15):
        monkeypatch.setattr(sizing, "rule", lambda: sizing.Rule(10, 2, 28, spare_percent=percent))
        _turn(events)
    assert [payload["slots_needed"] for _, payload in events.sent] == [6, 6]
    assert events.sent[0] == events.sent[1], "the event itself says nothing of the spare"


@pytest.mark.db
def test_the_plan_says_how_many_days_wanted_more_than_the_slots_needed_and_how_many_of_them_count(conn):
    _runs(conn, MAIN)
    for n, alive in ((9, 33), (8, 28), (4, 9), (0, 9)):
        record(conn, TODAY - timedelta(days=n), alive)
    plan = _plan(conn)
    assert plan is not None and (plan.slots_needed, plan.days_above, plan.counted_above) == (9, 2, 1)


@pytest.mark.db
def test_two_planners_may_keep_a_plan_at_the_same_moment(conn):
    """During a deploy two planners run side by side. Before any plan is kept, each writes the first row."""
    _runs(conn, MAIN)
    record(conn, TODAY, 14)
    plan = _plan(conn)
    assert plan is not None
    later = sizing.Plan(**{**vars(plan), "slots_needed": 9})
    failed: list[Exception] = []

    def keep_other() -> None:
        try:
            with db.connect(autocommit=True) as other:
                sizing.keep(other, later)
        except Exception as err:  # noqa: BLE001 - the test says what it was
            failed.append(err)

    second = threading.Thread(target=keep_other, daemon=True)
    with db.connect() as first, first.transaction():
        sizing.keep(first, plan)
        second.start()
        # It waits for the first planner's row, which is written but not yet committed.
        second.join(timeout=1)
        assert second.is_alive()
    second.join(timeout=30)
    assert failed == [] and sizing.kept(conn) == later


@pytest.mark.db
def test_a_plan_whose_records_are_gone_is_dropped(conn):
    _runs(conn, MAIN)
    record(conn, datetime.now(UTC).date(), 14)
    assert _turn(Events()) is not None and sizing.kept(conn) is not None
    conn.execute("DELETE FROM scheduler.demand_minute")
    assert _turn(Events()) is None and sizing.kept(conn) is None


@pytest.mark.db
def test_a_plan_kept_leaves_nothing_the_code_before_added_servers_would_act_on(conn):
    """A deploy that fails puts that code back, and it reads the same row: with a machine type to grow to, and since
    when, it would resize the main server."""
    _runs(conn, MAIN)
    record(conn, TODAY, 14)
    conn.execute(
        "INSERT INTO costs.size_plan (machine_type, slots_needed, days, days_above, counted_above, days_read, "
        "days_recorded, minutes, repeat_days, worked_out_at, later_machine_type, grow_since) VALUES "
        "('n2-highmem-32', 14, '[]', 0, 0, 28, 28, 10, 2, now(), 'e2-highmem-8', now())"
    )
    sizing.keep(conn, _plan(conn))
    row = conn.execute("SELECT machine_type, later_machine_type, grow_since FROM costs.size_plan").fetchone()
    assert row == ("e2-highmem-16", None, None)


def test_the_rule_reads_the_advanced_settings(monkeypatch):
    values = {
        "autoscale_minutes": 5,
        "autoscale_repeat_days": 1,
        "autoscale_days": Decimal("14"),
        "autoscale": True,
        "autoscale_spare_percent": 20,
    }
    monkeypatch.setattr(sizing.advanced, "values", lambda *keys: ({key: values[key] for key in keys}, {}))
    assert sizing.rule() == sizing.Rule(5, 1, 14, True, 20)


def _reads(monkeypatch, documents: dict[str, dict], fails: str = "") -> list[str]:
    """Makes the rule read these documents by kind, as it would the active versions, and returns the kinds as they
    are read. fails: a kind whose read fails."""
    read: list[str] = []

    def current(kind: str) -> dict:
        read.append(kind)
        if kind == fails:
            raise RuntimeError("the database cannot be reached")
        return documents.get(kind, {})

    # A stored value the reader leaves out is recorded for the whole process: keep the record to this test.
    monkeypatch.setattr(sizing.advanced, "_LEFT_OUT", set())
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", None)
    monkeypatch.setattr("meta_harness.config.store.current_document", current)
    return read


# The sizes auto-scaling once kept the main server between are saved with it, as production has them.
SAVED = {"autoscale": True, "autoscale_ceiling": "n2-highmem-32", "autoscale_spare_percent": 0}


def test_the_rule_reads_its_settings_in_one_read_and_a_saved_largest_size_is_no_part_of_it(monkeypatch):
    read = _reads(monkeypatch, {"advanced": SAVED})
    assert sizing.rule() == sizing.Rule(10, 2, 28, True, 0)
    assert read == ["advanced"]


def test_auto_scaling_is_off_while_its_settings_cannot_be_read(monkeypatch):
    _reads(monkeypatch, {"advanced": SAVED}, fails="advanced")
    assert sizing.rule() == sizing.Rule(10, 2, 28, False, 15)
