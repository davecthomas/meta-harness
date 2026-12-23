"""The size of VM the work's demand calls for: the rule over each minute's demand, the planner's pass that keeps what
it finds, and the event it sends when that changes."""

import asyncio
import threading
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pytest

from meta_harness import db, fallback, migrations
from meta_harness.costs import autoscale, machine, scale, sizing
from meta_harness.events import types

RULE = sizing.Rule(minutes=10, repeat_days=2, days=28)
TODAY = date(2026, 12, 10)
NOW = datetime(2026, 12, 10, 18, tzinfo=UTC)
# The sizes of a price list, as sizing.priced gives them.
SMALL = sizing.Priced("e2-highmem-8", 4, Decimal("0.36"))
RUNS = sizing.Priced("e2-highmem-16", 12, Decimal("0.72"))
LARGE = sizing.Priced("n2-highmem-32", 28, Decimal("2.10"))
HUGE = sizing.Priced("n2-highmem-48", 43, Decimal("3.14"))
SIZES = [SMALL, RUNS, LARGE, HUGE]
VM = machine.Size("e2-highmem-16", 12)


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


def _pick(days: list[sizing.Day], repeat_days: int = 2, runs: machine.Size | None = VM) -> tuple[str, str | None]:
    needed, _ = sizing.slots_needed(days, repeat_days)
    found = sizing.pick(needed, SIZES, runs, all(day.recorded for day in days))
    assert found is not None
    return found


def test_a_level_two_days_reached_picks_a_size_that_holds_it():
    days = _days(*[9] * 20, 14, *[9] * 5, 14, 3)
    needed, came_from = sizing.slots_needed(days, 2)
    assert needed == 14 and [day.day for day in came_from] == [date(2026, 12, 3), date(2026, 12, 9)]
    assert _pick(days) == ("n2-highmem-32", None)


def test_one_busy_day_keeps_the_size_unless_one_day_is_enough():
    days = _days(*[9] * 26, 33, 9)
    assert sizing.slots_needed(days, 2)[0] == 9 and _pick(days) == ("e2-highmem-16", None)
    assert _pick(days, repeat_days=1) == ("n2-highmem-48", None)
    # A level no size holds picks the one with the most slots.
    beyond = _days(*[9] * 26, 60, 9)
    assert _pick(beyond, repeat_days=1) == ("n2-highmem-48", None)


def test_one_burst_over_two_days_next_to_each_other_counts_once():
    # Production's burst of Dec 4, by days that cut it in two: 33, then 28.
    days = _days(*[9] * 10, 33, 28, *[9] * 16)
    needed, came_from = sizing.slots_needed(days, 2)
    assert needed == 9 and _pick(days) == ("e2-highmem-16", None)
    assert len(sizing.counted(days, 10)) == 1
    assert 33 in [day.demand for day in came_from], "the busiest of the days that count come first"
    # With no demand but the burst's, no level counts on two days.
    assert sizing.slots_needed(_days(0, 33, 28, 0), 2) == (0, [])
    assert sizing.slots_needed(days, 1)[0] == 33


def test_two_days_with_one_between_them_count_twice_and_three_in_a_row_count_as_two():
    apart = _days(*[9] * 20, 14, 9, 14, *[9] * 5)
    needed, came_from = sizing.slots_needed(apart, 2)
    assert needed == 14 and _pick(apart) == ("n2-highmem-32", None)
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


def test_no_size_that_holds_no_run_is_picked():
    # capacity.slots gives a small machine no slot, and a sysadmin may list one.
    none = sizing.Priced("e2-highmem-2", 0, Decimal("0.09"))
    assert sizing.pick(0, [none, *SIZES], VM, True) == ("e2-highmem-8", None)
    assert sizing.pick(0, [none, *SIZES], None, True) == ("e2-highmem-8", None)


def test_a_smaller_size_waits_until_every_day_is_recorded():
    assert _pick(_days(*[3] * 28)) == ("e2-highmem-8", None)
    assert _pick(_days(None, *[3] * 27)) == ("e2-highmem-16", "e2-highmem-8")
    # A larger one does not wait.
    assert _pick(_days(None, 14, 3, 14)) == ("n2-highmem-32", None)


def test_fewer_days_of_demand_than_the_rule_asks_for_need_no_slot():
    assert sizing.slots_needed(_days(0, 0, 14), 2) == (0, [])
    assert sizing.slots_needed(_days(None, None, 14), 2) == (0, [])


def test_a_vm_larger_than_any_listed_size_is_kept_while_the_work_wants_more_than_the_list_holds():
    vast = machine.Size("n2-highmem-128", 100)
    assert sizing.pick(60, SIZES, vast, True) == ("n2-highmem-128", None)
    assert sizing.pick(20, SIZES, vast, True) == ("n2-highmem-32", None)
    assert sizing.pick(60, SIZES, VM, True) == ("n2-highmem-48", None)


def test_the_cheapest_of_the_sizes_that_hold_it_is_picked_and_a_cheaper_one_with_as_many_slots_does_not_wait():
    dear = sizing.Priced("n2-standard-32", 12, Decimal("1.55"))
    assert sizing.pick(9, [*SIZES, dear], machine.Size("n2-standard-32", 12), False) == ("e2-highmem-16", None)


def _bounded(
    needed: int, recorded: bool = True, runs: machine.Size | None = VM, **settings: Any
) -> tuple[str, str | None] | None:
    by = sizing.Rule(minutes=10, repeat_days=2, days=28, **settings)
    return sizing.pick(needed, SIZES, runs, recorded, sizing.bounds(by, SIZES, runs))


def test_the_pick_holds_no_fewer_than_the_smallest_size_and_no_more_than_the_largest():
    assert _bounded(3) == ("e2-highmem-8", None)
    assert _bounded(3, floor="e2-highmem-16") == ("e2-highmem-16", None)
    assert _bounded(3, floor="n2-highmem-32") == ("n2-highmem-32", None), "room kept for work a sysadmin knows of"
    assert _bounded(40, ceiling="n2-highmem-32") == ("n2-highmem-32", None)
    assert _bounded(9, ceiling="n2-highmem-32") == ("e2-highmem-16", None)
    # A VM above the largest size comes down to it, once every day is recorded.
    above = machine.Size("n2-highmem-48", 43)
    assert _bounded(40, runs=above, ceiling="n2-highmem-32") == ("n2-highmem-32", None)
    assert _bounded(40, recorded=False, runs=above, ceiling="n2-highmem-32") == ("n2-highmem-48", "n2-highmem-32")


def test_above_the_largest_size_the_cheapest_with_as_many_slots_is_picked():
    dear = sizing.Priced("n2-standard-64", 28, Decimal("3.00"))
    sizes = [*SIZES, dear]
    by = sizing.Rule(minutes=10, repeat_days=2, days=28, ceiling="n2-standard-64")
    assert sizing.pick(40, sizes, VM, True, sizing.bounds(by, sizes, VM)) == ("n2-highmem-32", None)


def test_a_saved_size_no_longer_listed_stops_the_pick_at_the_vms_size():
    assert _bounded(40, ceiling="n2-highmem-64") == ("e2-highmem-16", None), "it does not grow"
    assert _bounded(3, ceiling="n2-highmem-64") == ("e2-highmem-8", None), "it still shrinks"
    assert _bounded(3, floor="e2-highmem-4") == ("e2-highmem-16", None), "it does not shrink"
    assert _bounded(14, floor="e2-highmem-4") == ("n2-highmem-32", None), "it still grows"


def test_with_no_largest_size_set_machine_prices_alone_limits_the_pick():
    for on in (True, False):
        assert sizing.bounds(sizing.Rule(10, 2, 28, on=on), SIZES, VM) == sizing.Bounds(least=0, most=None)
        assert _bounded(40, on=on) == ("n2-highmem-48", None)
    # A saved one that has left Machine prices still stands for the VM's own size.
    gone = sizing.Rule(10, 2, 28, on=True, ceiling="n2-highmem-64")
    assert sizing.bounds(gone, SIZES, VM) == sizing.Bounds(least=0, most=12)


@pytest.mark.parametrize(
    ("level", "slots"), [(0, 0), (3, 4), (4, 5), (10, 12), (11, 13), (20, 23), (24, 28), (25, 29), (100, 115)]
)
def test_the_spare_is_rounded_up_to_a_whole_sandbox(level, slots):
    assert sizing.with_spare(level, 15) == slots
    assert sizing.with_spare(level, 0) == level


def _span(
    runs: machine.Size | None = VM, sizes: list[sizing.Priced] = SIZES, **settings: Any
) -> tuple[str, str] | None:
    found = sizing.span(sizing.Rule(10, 2, 28, **settings), sizes, runs)
    return (found[0].machine_type, found[1].machine_type) if found else None


def test_the_span_is_the_smallest_and_the_largest_size_the_rule_may_pick():
    assert _span() == _span(on=True) == _span(runs=None) == ("e2-highmem-8", "n2-highmem-48")
    assert _span(floor="e2-highmem-16", ceiling="n2-highmem-32") == ("e2-highmem-16", "n2-highmem-32")
    assert _span(floor="n2-highmem-32", ceiling="n2-highmem-32") == ("n2-highmem-32", "n2-highmem-32")
    # A saved size that has left Machine prices stands for the VM's own.
    assert _span(ceiling="n2-highmem-64") == ("e2-highmem-8", "e2-highmem-16")
    assert _span(floor="e2-highmem-4") == ("e2-highmem-16", "n2-highmem-48")
    # Of two sizes with as many slots it is the cheaper, as the pick is, and a size that holds no run is neither end.
    dear, none = (
        sizing.Priced("n2-standard-96", 43, Decimal("4.00")),
        sizing.Priced("e2-highmem-2", 0, Decimal("0.09")),
    )
    assert _span(sizes=[none, *SIZES, dear]) == ("e2-highmem-8", "n2-highmem-48")
    assert _span(sizes=[none]) is None and _span(sizes=[]) is None


def test_a_size_of_the_same_price_never_moves_the_vm():
    twin = sizing.Priced("e2-custom-16", 12, Decimal("0.72"))
    assert sizing.pick(9, [twin, *SIZES], VM, True) == ("e2-highmem-16", None)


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
    monkeypatch.setattr(sizing, "priced", lambda: SIZES)
    tables = ("scheduler.demand_minute", "costs.size_plan", "costs.machine_size")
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


def _runs(conn: Any, size: machine.Size, at: datetime) -> None:
    machine.add(conn, Events(), size, at, machine.last(conn), "x")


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

    _runs(conn, VM, NOW - timedelta(days=40))
    record(conn, TODAY - timedelta(days=6), 12, 2)
    record(conn, TODAY, 14)
    plan = _turn(events)
    assert plan is not None and sizing.kept(conn) == plan
    assert (plan.machine_type, plan.slots_needed, plan.days_recorded, plan.days_read) == ("n2-highmem-32", 14, 2, 28)
    [(name, payload)] = events.sent
    assert name == "vm_size_planned" and payload == {
        "slots_needed": 14,
        "days": [{"day": "2026-12-04", "demand": 14}, {"day": "2026-12-10", "demand": 14}],
        "days_read": 28,
        "days_recorded": 2,
        "minutes": 10,
        "repeat_days": 2,
        "machine_type": "n2-highmem-32",
        "slots": 28,
        "from_machine_type": "e2-highmem-16",
        "from_slots": 12,
        "waits": "off",
    }
    [schema] = [t.json_schema for t in types.REGISTRY if t.name == "vm_size_planned"]
    assert set(payload) == set(schema["properties"])

    # The same pick and the same slots needed: the row is kept again, and nothing is told.
    record(conn, TODAY - timedelta(days=3), 2)
    again = _turn(events)
    assert again is not None and again.days_recorded == 3 and len(events.sent) == 1

    # The demand falls, with 25 days not recorded: the VM's size stays, and the event says what the smaller one waits on.
    conn.execute("DELETE FROM scheduler.demand_minute WHERE alive > 2")
    record(conn, TODAY, 3)
    later = _turn(events)
    assert later is not None and (later.machine_type, later.later_machine_type) == ("e2-highmem-16", "e2-highmem-8")
    assert events.sent[-1][1]["waits"] == "days" and events.sent[-1][1]["machine_type"] == "e2-highmem-8"
    assert len(events.sent) == 2


@pytest.mark.db
@pytest.mark.parametrize(
    ("level", "runs", "picked"),
    [
        (10, VM, "e2-highmem-16"),
        (11, VM, "n2-highmem-32"),
        (25, machine.Size("n2-highmem-32", 28), "n2-highmem-48"),
        (24, machine.Size("n2-highmem-32", 28), "n2-highmem-32"),
        (3, VM, "e2-highmem-8"),
        (4, VM, "e2-highmem-16"),
    ],
)
def test_the_size_is_picked_for_the_level_and_its_spare(conn, monkeypatch, level, runs, picked):
    sizes = [SMALL, RUNS, LARGE, sizing.Priced("n2-highmem-48", 44, Decimal("3.14"))]
    monkeypatch.setattr(sizing, "priced", lambda: sizes)
    _runs(conn, runs, NOW - timedelta(days=40))
    # A record of every day, or a smaller size would wait for them.
    for n in range(28):
        record(conn, TODAY - timedelta(days=n), level)
    plan = sizing.work_out(conn, NOW, sizing.Rule(10, 2, 28, spare_percent=15))[0]
    assert plan is not None and (plan.machine_type, plan.later_machine_type) == (picked, None)
    assert plan.slots_needed == level, "the level of demand, with no spare in it"
    assert plan.slots_with_spare == sizing.with_spare(level, 15) and plan.days_above == 0


@pytest.mark.db
def test_the_plan_keeps_its_spare_and_every_reader_gives_it(conn):
    _runs(conn, VM, NOW - timedelta(days=40))
    for n in (0, 6):
        record(conn, TODAY - timedelta(days=n), 11)
    by = sizing.Rule(10, 2, 28, spare_percent=15)
    plan = sizing.work_out(conn, NOW, by)[0]
    sizing.keep(conn, plan)
    assert plan is not None and plan.spare_percent == 15 and sizing.kept(conn) == plan
    readers = (sizing.due(conn), sizing.served(conn), sizing.demand(conn, by, sizing.read_days(conn, by, TODAY)))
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
    """The page's sentence says the spare, so it must read the plan again, though the size picked is the same."""
    today = datetime.now(UTC).date()
    _runs(conn, VM, datetime.now(UTC) - timedelta(days=40))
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
    _runs(conn, VM, NOW - timedelta(days=40))
    for n, alive in ((9, 33), (8, 28), (4, 9), (0, 9)):
        record(conn, TODAY - timedelta(days=n), alive)
    plan = sizing.work_out(conn, NOW)[0]
    assert plan is not None and (plan.slots_needed, plan.days_above, plan.counted_above) == (9, 2, 1)
    assert plan.machine_type == "e2-highmem-16"


@pytest.mark.db
def test_two_planners_may_keep_a_plan_at_the_same_moment(conn):
    """During a deploy two planners run side by side. Before any plan is kept, each writes the first row."""
    record(conn, TODAY, 14)
    plan = sizing.work_out(conn, NOW)[0]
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
def test_with_no_size_that_holds_a_run_there_is_no_plan(conn, monkeypatch):
    record(conn, TODAY, 1)
    monkeypatch.setattr(sizing, "priced", lambda: [sizing.Priced("e2-highmem-2", 0, Decimal("0.09"))])
    assert sizing.work_out(conn, NOW)[0] is None


@pytest.mark.db
def test_a_plan_whose_records_are_gone_is_dropped(conn):
    record(conn, datetime.now(UTC).date(), 14)
    assert _turn(Events()) is not None and sizing.kept(conn) is not None
    conn.execute("DELETE FROM scheduler.demand_minute")
    assert _turn(Events()) is None and sizing.kept(conn) is None


@pytest.mark.db
def test_another_size_is_due_with_its_cost_until_the_vm_runs_it(conn):
    assert sizing.due(conn) is None
    _runs(conn, VM, NOW - timedelta(days=40))
    record(conn, TODAY - timedelta(days=6), 14)
    record(conn, TODAY, 14)
    sizing.keep(conn, sizing.work_out(conn, NOW)[0])
    due = sizing.due(conn)
    assert due is not None and (due["machine_type"], due["slots"], due["vm_slots"]) == ("n2-highmem-32", 28, 12)
    assert due["more_per_month"] == Decimal("1.38") * 24 * scale.DAYS_A_MONTH and due["case"] == sizing.LARGER
    served = sizing.served(conn)
    assert served is not None and served["case"] == "larger" and served["runs"]["slots"] == 12

    _runs(conn, machine.Size("n2-highmem-32", 28), NOW)
    assert sizing.due(conn) is None
    served = sizing.served(conn)
    assert served is not None and served["case"] == "keep"


@pytest.mark.db
def test_a_size_taken_out_of_machine_prices_is_not_asked_for(conn, monkeypatch):
    _runs(conn, VM, NOW - timedelta(days=40))
    record(conn, TODAY - timedelta(days=6), 14)
    record(conn, TODAY, 14)
    sizing.keep(conn, sizing.work_out(conn, NOW)[0])
    monkeypatch.setattr(sizing, "priced", lambda: [SMALL, RUNS])
    assert sizing.due(conn) is None
    served = sizing.served(conn)
    assert served is not None and served["case"] is None


def test_the_rule_reads_the_advanced_settings(monkeypatch):
    values = {
        "autoscale_minutes": 5,
        "autoscale_repeat_days": 1,
        "autoscale_days": Decimal("14"),
        "autoscale": True,
        "autoscale_ceiling": "n2-highmem-32",
        "autoscale_floor": None,
        "autoscale_spare_percent": 20,
    }
    stored = {"autoscale_ceiling": "n2-highmem-32"}
    monkeypatch.setattr(sizing.advanced, "values", lambda *keys: ({key: values[key] for key in keys}, stored))
    assert sizing.rule() == sizing.Rule(5, 1, 14, True, "n2-highmem-32", None, 20)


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


SAVED = {"autoscale": True, "autoscale_ceiling": "n2-highmem-32", "autoscale_spare_percent": 0}


def test_the_rule_reads_its_settings_in_one_read(monkeypatch):
    read = _reads(monkeypatch, {"advanced": SAVED})
    assert sizing.rule() == sizing.Rule(10, 2, 28, True, "n2-highmem-32", None, 0)
    assert sorted(read) == ["advanced", "machine_prices"]


@pytest.mark.parametrize("fails", ["advanced", "machine_prices"])
def test_settings_that_cannot_be_read_never_leave_auto_scaling_on_with_no_largest_size(monkeypatch, fails):
    """A read for each setting let one that failed lift the largest size alone: on, and no limit."""
    _reads(monkeypatch, {"advanced": SAVED}, fails=fails)
    by = sizing.rule()
    assert by == sizing.Rule(10, 2, 28, False, None, None, 15)
    assert not by.on


@pytest.mark.parametrize("bad", [5, "not a machine type!"])
def test_a_stored_largest_size_a_save_would_refuse_stands_for_the_vms_own(monkeypatch, bad):
    _reads(monkeypatch, {"advanced": {**SAVED, "autoscale_ceiling": bad}})
    by = sizing.rule()
    assert by.on and by.ceiling == str(bad)
    sizes = [sizing.Priced("e2-highmem-16", 12, Decimal("0.72")), sizing.Priced("n2-highmem-48", 44, Decimal("3.14"))]
    assert sizing.bounds(by, sizes, machine.Size("e2-highmem-16", 12)).most == 12
