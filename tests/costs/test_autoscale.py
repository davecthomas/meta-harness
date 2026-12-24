"""Auto-scaling: the planner's pass that asks for the VM's next size at a moment that stops no run, the buttons a
sysadmin has on it, and what the Scale and cost page and the needs read of it."""

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from meta_harness import auth, code_hosts, db, migrations, said
from meta_harness.config import store as config
from meta_harness.costs import autoscale, machine, resizes, restart, scale, sizing
from meta_harness.scheduler import admission, drain, slots

from .test_sizing import SIZES, VM, Events, record

pytestmark = pytest.mark.db

NOW = datetime(2026, 12, 10, 18, tzinfo=UTC)
HOUR = timedelta(hours=1)
LARGE = machine.Size("n2-highmem-32", 28)
SMALL = machine.Size("e2-highmem-8", 4)
TABLES = (
    "scheduler.demand_minute",
    "scheduler.sandbox_slot",
    "costs.size_plan",
    "costs.machine_size",
    "costs.size_ask",
)


@pytest.fixture(scope="module", autouse=True)
def migrated():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture
def conn():
    with db.connect(autocommit=True) as conn:
        for table in TABLES:
            conn.execute(f"DELETE FROM {table}")
        # A drain that a deploy ended in another file's test is later than NOW, so it would end this file's deploys.
        admission.set_draining(False, "test", None)
        yield conn
        for table in TABLES:
            conn.execute(f"DELETE FROM {table}")
        admission.set_draining(False, "test", None)


class Planner:
    """The planner's pass at a time the test sets, with every deploy it starts."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = NOW
        self.settings: dict[str, Any] = {"on": True, "ceiling": "n2-highmem-48", "floor": None}
        self.events = Events()
        self.deploys: list[dict[str, str]] = []
        self.github: Exception | None = None
        planner = self

        class Clock(datetime):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:
                return planner.now

        async def start_workflow(host: Any, repo: str, workflow: str, branch: str, inputs: dict[str, str]) -> None:
            planner.deploys.append(inputs)
            if planner.github:
                raise planner.github

        monkeypatch.setattr(autoscale, "datetime", Clock)
        monkeypatch.setattr(restart, "datetime", Clock)
        monkeypatch.setattr(sizing, "rule", lambda: sizing.Rule(10, 2, 28, **planner.settings))
        monkeypatch.setattr(sizing, "priced", lambda: SIZES)
        monkeypatch.setattr(restart, "own_repo", lambda: ("octo/muxxy", ""))
        monkeypatch.setattr(code_hosts.GitHub, "start_workflow", start_workflow)

    def turn(self, after: timedelta = timedelta(0)) -> str:
        """Runs the pass, after some time. Returns what the last event says the move waits for."""
        self.now += after
        asyncio.run(autoscale.turn(self.events))
        return self.events.sent[-1][1]["waits"] if self.events.sent else ""


@pytest.fixture
def planner(conn, monkeypatch) -> Planner:
    return Planner(monkeypatch)


def _wants(conn: Any, sandboxes: int, days: int = 28, today: date = NOW.date()) -> None:
    """The work wanted this many sandboxes on each of the last days."""
    conn.execute("DELETE FROM scheduler.demand_minute")
    for n in range(days):
        record(conn, today - timedelta(days=n), sandboxes)


def _vm(conn: Any, size: machine.Size, at: datetime) -> None:
    machine.add(conn, Events(), size, at, machine.last(conn), "x")


def _sandbox(run_id: str = "r-1") -> None:
    slots.ask(run_id)


def _asks(conn: Any) -> list[tuple]:
    return conn.execute(
        "SELECT machine_type, asked_by, when_quiet, outcome FROM costs.size_ask ORDER BY asked_at"
    ).fetchall()


def _quiet_deploy(conn: Any, now: datetime) -> str:
    """A deploy reads the ask, and starts a drain when the moment is quiet."""
    return restart.for_deploy(conn, now, lambda: drain.quiet(conn, Events(), 60))


# With the switch off.


def test_with_auto_scaling_off_a_larger_pick_makes_no_ask_and_starts_no_deploy(conn, planner):
    planner.settings = {"on": False, "ceiling": None, "floor": None}
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14)
    assert planner.turn() == "off"
    for _ in range(3):
        planner.turn(after=25 * HOUR)
    plan = sizing.kept(conn)
    assert plan is not None and plan.machine_type == "n2-highmem-32" and plan.grow_since is None
    assert _asks(conn) == [] and planner.deploys == []
    # The one difference is the word the event carries.
    assert [payload["waits"] for _, payload in planner.events.sent] == ["off"]


# Growing.


def test_muxxy_asks_at_the_first_pass_with_no_sandbox_alive(conn, planner):
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)
    _sandbox()
    assert planner.turn() == "quiet"
    assert planner.turn(after=timedelta(minutes=5)) == "quiet"
    assert _asks(conn) == [] and planner.deploys == []

    slots.release("r-1")
    assert planner.turn(after=timedelta(minutes=5)) == "deploy"
    assert _asks(conn) == [("n2-highmem-32", "auto-scaling", True, None)]
    assert planner.deploys == [{}], "the deploy is given no size, so it reads the ask and looks again"
    # The pass started no drain: only the deploy does.
    with db.connect() as other:
        row = other.execute("SELECT draining FROM scheduler.kill_switch WHERE id = 1").fetchone()
    assert not (row and row[0])

    # The deploy applies it, and the planner starts on the new size.
    assert _quiet_deploy(conn, planner.now) == "n2-highmem-32"
    _vm(conn, LARGE, planner.now)
    restart.settle(conn, "n2-highmem-32", planner.now)
    assert planner.turn(after=HOUR) == ""
    assert _asks(conn) == [("n2-highmem-32", "auto-scaling", True, "done")] and len(planner.deploys) == 1


def test_a_grow_with_no_quiet_moment_stops_waiting_for_one_after_a_day_and_not_before(conn, planner):
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)
    _sandbox()
    planner.turn()
    assert planner.turn(after=24 * HOUR - timedelta(minutes=1)) == "quiet"
    assert _asks(conn) == [] and planner.deploys == []
    assert planner.turn(after=timedelta(minutes=1)) == "deploy"
    assert _asks(conn) == [("n2-highmem-32", "auto-scaling", False, None)] and planner.deploys == [{}]


def test_an_open_ask_that_found_no_quiet_moment_is_the_one_that_stops_waiting(conn, planner):
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)
    planner.turn()
    # A sandbox started while the deploy got ready, so it applied nothing and counted no try.
    _sandbox()
    assert _quiet_deploy(conn, NOW + timedelta(minutes=20)) == ""
    assert planner.turn(after=HOUR) == "quiet"
    slots.release("r-1")
    assert planner.turn(after=HOUR) == "quiet" and len(planner.deploys) == 1, "one deploy in 24 hours"
    _sandbox()
    assert planner.turn(after=22 * HOUR) == "deploy"
    assert _asks(conn) == [("n2-highmem-32", "auto-scaling", False, None)] and planner.deploys == [{}, {}]


def test_muxxy_starts_no_second_deploy_in_a_day_even_for_another_size_or_after_a_restart(conn, planner, monkeypatch):
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)
    planner.turn()
    assert planner.deploys == [{}]
    # The work now calls for a larger size still: the ask is another, and waits for its deploy. A planner that has
    # just started knows of the last one from the database.
    _wants(conn, 33, days=7)
    fresh = Planner(monkeypatch)
    fresh.now = NOW
    assert fresh.turn(after=23 * HOUR) == "quiet"
    assert _asks(conn) == [
        ("n2-highmem-32", "auto-scaling", True, "canceled"),
        ("n2-highmem-48", "auto-scaling", True, None),
    ]
    assert fresh.deploys == []
    fresh.turn(after=HOUR)
    assert fresh.deploys == [{}]


def test_a_deploy_github_would_not_start_counts_and_is_tried_again_a_day_later(conn, planner, caplog):
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)
    planner.github = code_hosts.CodeHostError("GitHub POST answered 502", True, 502)
    with caplog.at_level(logging.WARNING, logger="meta_harness.costs"):
        planner.turn()
        planner.turn(after=HOUR)
    assert [r.message for r in caplog.records] == ["could not start a deploy for a new size: GitHub POST answered 502"]
    assert len(planner.deploys) == 1 and restart.open_ask(conn) is not None
    planner.github = None
    planner.turn(after=23 * HOUR)
    assert len(planner.deploys) == 2


def test_a_turn_waits_for_the_size_the_planner_started_on(conn, planner):
    """Or the first turn after a resize would read the size from before, and ask for the same move again."""
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)

    async def start() -> None:
        async def size() -> None:
            await asyncio.sleep(0.05)
            await asyncio.to_thread(_vm, conn, LARGE, NOW)

        await autoscale.turn(planner.events, asyncio.create_task(size()))

    asyncio.run(start())
    assert planner.deploys == [] and _asks(conn) == []


# Shrinking.


def test_a_smaller_size_is_asked_for_once_every_day_is_recorded_and_always_waits_for_a_quiet_moment(conn, planner):
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 3, days=27)
    assert planner.turn() == "days"
    assert _asks(conn) == [] and planner.deploys == []

    _wants(conn, 3)
    _sandbox()
    assert planner.turn() == "quiet"
    for day in (1, 2, 3):
        record(conn, NOW.date() + timedelta(days=day), 3)
        assert planner.turn(after=24 * HOUR) == "quiet"
    assert _asks(conn) == [] and planner.deploys == []

    slots.release("r-1")
    assert planner.turn(after=HOUR) == "deploy"
    assert _asks(conn) == [("e2-highmem-8", "auto-scaling", True, None)]
    _sandbox()
    assert _quiet_deploy(conn, planner.now) == ""
    for day in (4, 5):
        record(conn, NOW.date() + timedelta(days=day), 3)
        planner.turn(after=24 * HOUR)
    assert _asks(conn) == [("e2-highmem-8", "auto-scaling", True, None)], "it never loses when_quiet"
    assert len(planner.deploys) == 1


# Canceling.


def test_an_ask_that_no_longer_fits_the_pick_is_canceled(conn, planner):
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)
    planner.turn()
    _wants(conn, 9, days=7)
    assert planner.turn(after=HOUR) == ""
    assert _asks(conn) == [("n2-highmem-32", "auto-scaling", True, "canceled")]


def test_turning_auto_scaling_off_cancels_muxxys_ask_and_leaves_a_persons(conn, planner):
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)
    planner.turn()
    planner.settings["on"] = False
    assert planner.turn(after=timedelta(minutes=1)) == "off"
    assert _asks(conn) == [("n2-highmem-32", "auto-scaling", True, "canceled")]

    restart.ask(conn, "e2-highmem-8", "ada", planner.now)
    planner.turn(after=30 * HOUR)
    left = restart.open_ask(conn)
    assert left is not None and left.asked_by == "ada" and len(planner.deploys) == 1


# Failing.


def _fails(conn: Any, planner: Planner) -> None:
    """Three deploys try Muxxy's ask, and none moves the VM."""
    planner.turn()
    for _ in range(restart.MAX_TRIES):
        assert restart.for_deploy(conn, planner.now, lambda: True) == "n2-highmem-32"
    planner.turn(after=restart.DEPLOY_MOST)


def test_a_move_no_deploy_could_make_is_not_asked_for_again_until_try_again(conn, planner, caplog):
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)
    with caplog.at_level(logging.ERROR, logger="meta_harness.costs"):
        _fails(conn, planner)
    assert [r.getMessage() for r in caplog.records] == [
        "auto-scaling could not move the VM to n2-highmem-32 in 3 deploys"
    ]
    assert planner.events.sent[-1][1]["waits"] == "failed"
    planner.turn(after=72 * HOUR)
    assert _asks(conn) == [("n2-highmem-32", "auto-scaling", True, "failed")] and len(planner.deploys) == 1

    with TestClient(_app(planner), raise_server_exceptions=False) as client:
        wrong = client.post("/v1/costs/scale/try-again", json={"machine_type": "n2-highmem-48"})
        assert wrong.status_code == 409
        answer = client.post("/v1/costs/scale/try-again", json={"machine_type": "n2-highmem-32"}).json()
    assert answer["started"] is True and answer["ask"]["asked_by"] == "auto-scaling"
    assert len(planner.deploys) == 2 and _asks(conn)[-1] == ("n2-highmem-32", "auto-scaling", False, None)


def test_an_admins_failed_ask_keeps_its_own_error(conn, caplog):
    restart.ask(conn, "n2-highmem-32", "ada", NOW)
    with caplog.at_level(logging.ERROR, logger="meta_harness.costs"):
        for _ in range(restart.MAX_TRIES + 1):
            restart.for_deploy(conn, NOW)
    assert [r.getMessage() for r in caplog.records] == [
        "the VM did not move to the size an admin asked for in 3 deploys: n2-highmem-32"
    ]


def test_try_again_with_a_sandbox_alive_waits_for_the_first_quiet_moment(conn, planner):
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)
    _fails(conn, planner)
    _sandbox()
    with TestClient(_app(planner)) as client:
        answer = client.post("/v1/costs/scale/try-again", json={"machine_type": "n2-highmem-32"}).json()
    assert answer["started"] is False and answer["why"] == "" and len(planner.deploys) == 1
    assert _asks(conn)[-1] == ("n2-highmem-32", "auto-scaling", True, None)


# A sysadmin's buttons.


USER = {"X-MH-Role": "user", "X-MH-Actor": "pat@example.com"}


def _app(planner: Planner) -> FastAPI:
    app = FastAPI(dependencies=[Depends(auth.held_to_table)])
    said.install_scrubber(app)
    restart.register(app, lambda: "ada", planner.events)
    autoscale.register(app, lambda: "ada")
    return app


def test_move_now_moves_the_vm_whatever_runs_and_does_not_count_as_muxxys_own_deploy(conn, planner):
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)
    _sandbox()
    planner.turn()
    with TestClient(_app(planner), raise_server_exceptions=False) as client:
        for body in ({"machine_type": "n2-highmem-48"}, {"machine_type": "e2-highmem-16"}):
            assert client.post("/v1/costs/scale/move-now", json=body).status_code == 409
        for path in ("move-now", "try-again"):
            body = {"machine_type": "n2-highmem-32"}
            assert client.post(f"/v1/costs/scale/{path}", json=body, headers=USER).status_code == 403
        answer = client.post("/v1/costs/scale/move-now", json={"machine_type": "n2-highmem-32"}).json()
        assert answer["started"] is True and answer["ask"]["when_quiet"] is False
        assert planner.deploys == [{}] and restart.self_started(conn) is None
        again = client.post("/v1/costs/scale/move-now", json={"machine_type": "n2-highmem-32"})
        assert again.status_code == 409, "a deploy is moving it already"
    assert planner.turn(after=timedelta(minutes=5)) == "deploy" and len(planner.deploys) == 1


def test_move_now_changes_muxxys_open_ask(conn, planner):
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)
    planner.turn()
    _sandbox()
    assert _quiet_deploy(conn, planner.now) == ""
    with TestClient(_app(planner)) as client:
        assert client.post("/v1/costs/scale/move-now", json={"machine_type": "n2-highmem-32"}).json()["started"]
    assert _asks(conn) == [("n2-highmem-32", "auto-scaling", False, None)] and len(planner.deploys) == 2


@pytest.fixture
def saved(conn, planner, monkeypatch):
    """The settings read from the database with auto-scaling on, as a sysadmin saved them."""
    monkeypatch.setattr(config, "from_database", lambda: True)
    monkeypatch.setattr(config, "_cache", {})
    _forget_settings(conn)
    config._insert(conn, "advanced", {"autoscale": True, "task_steps": 40}, "ada", "", "edit", None)
    monkeypatch.setattr(
        sizing,
        "rule",
        lambda: sizing.Rule(10, 2, 28, config.active(conn, "advanced")["document"]["autoscale"], "n2-highmem-48"),
    )
    yield
    _forget_settings(conn)


def _forget_settings(conn: Any) -> None:
    conn.execute("DELETE FROM config.active WHERE kind = 'advanced'")
    conn.execute("DELETE FROM config.config_version WHERE kind = 'advanced'")


def test_a_restart_turns_auto_scaling_off_and_muxxy_asks_no_more_until_it_is_on(conn, planner, saved):
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)
    planner.turn()
    planner.now += HOUR
    with TestClient(_app(planner)) as client:
        answer = client.post("/v1/costs/scale/restart", json={"machine_type": "e2-highmem-8"}).json()
    assert answer["started"] is True and planner.deploys == [{}, {"machine_type": "e2-highmem-8"}]
    current = config.active(conn, "advanced")
    assert current["document"] == {"autoscale": False, "task_steps": 40} and current["edited_by"] == "ada"
    assert ("config_changed", "advanced") in [(name, p.get("kind")) for name, p in planner.events.sent]
    planner.turn(after=48 * HOUR)
    assert [ask[:2] for ask in _asks(conn)] == [("n2-highmem-32", "auto-scaling"), ("e2-highmem-8", "ada")]
    assert len(planner.deploys) == 2


def test_staying_on_the_vms_size_cancels_muxxys_ask_and_turns_auto_scaling_off(conn, planner, saved):
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)
    planner.turn()
    with TestClient(_app(planner)) as client:
        answer = client.post("/v1/costs/scale/restart", json={"machine_type": "e2-highmem-16"}).json()
        assert answer["canceled"]["machine_type"] == "n2-highmem-32" and answer["started"] is False
        # Pressed again, there is nothing to cancel or turn off, and no new version is saved.
        version = config.active(conn, "advanced")["version"]
        client.post("/v1/costs/scale/restart", json={"machine_type": "e2-highmem-16"})
    assert config.active(conn, "advanced")["version"] == version
    planner.turn(after=48 * HOUR)
    assert len(planner.deploys) == 1 and restart.open_ask(conn) is None


# What the page and the needs read.


def test_the_page_reads_where_the_move_stands(conn, planner, monkeypatch):
    monkeypatch.setattr(scale, "_profiles", lambda: {"lean": {"resources": {"memory_gb": 6}}})
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)
    _sandbox()
    planner.turn()
    served = scale.answer(conn, NOW, lambda first, last: 4, None)["autoscale"]
    assert served == {
        "on": True,
        "ceiling": "n2-highmem-48",
        "floor": None,
        "between": {
            "smallest": {"machine_type": "e2-highmem-8", "slots": 4, "usd_per_month": 262.66},
            "largest": {"machine_type": "n2-highmem-48", "slots": 43, "usd_per_month": 2290.94},
            "now": {"machine_type": "e2-highmem-16", "slots": 12, "usd_per_month": 525.31},
        },
        "waits": "quiet",
        "machine_type": "n2-highmem-32",
        "tries": 0,
        "not_before": None,
        "by": (NOW + 24 * HOUR).isoformat(),
    }

    slots.release("r-1")
    planner.turn(after=HOUR)
    assert autoscale.served(conn, planner.now)["waits"] == "deploy"
    [resize] = resizes.recent(conn, None, planner.now)
    assert (resize["asked_by"], resize["when_quiet"]) == ("auto-scaling", True)
    # A sandbox started first. Muxxy starts no other deploy until a day after this one.
    _sandbox()
    _quiet_deploy(conn, planner.now)
    stands = autoscale.served(conn, planner.now)
    after = (NOW + 25 * HOUR).isoformat()
    assert (stands["waits"], stands["not_before"], stands["by"]) == ("quiet", after, after)


def _between(conn: Any, planner: Planner, **settings: Any) -> tuple[str, str, str | None] | None:
    """The machine types of the smallest size, the largest and the VM's own, as the page is served them."""
    planner.settings = {"on": True, **settings}
    found = autoscale.served(conn, NOW)["between"]
    if found is None:
        return None
    now = found["now"]
    return found["smallest"]["machine_type"], found["largest"]["machine_type"], now and now["machine_type"]


def test_the_page_is_served_the_sizes_muxxy_keeps_the_vm_between(conn, planner, monkeypatch):
    # With no size recorded for the VM there is still a range.
    assert _between(conn, planner) == ("e2-highmem-8", "n2-highmem-48", None)
    _vm(conn, VM, NOW - timedelta(days=40))
    own = "e2-highmem-16"
    assert _between(conn, planner) == ("e2-highmem-8", "n2-highmem-48", own)
    assert _between(conn, planner, floor=own, ceiling="n2-highmem-32") == (own, "n2-highmem-32", own)
    assert _between(conn, planner, floor=own, ceiling=own) == (own, own, own)
    # A largest size that has left Machine prices stands for the VM's own.
    assert _between(conn, planner, ceiling="n2-highmem-64") == ("e2-highmem-8", own, own)

    # What Machine prices does not say of the VM's own size is not known.
    _vm(conn, machine.Size("n2-custom-4", None), NOW - timedelta(days=1))
    assert _between(conn, planner) == ("e2-highmem-8", "n2-highmem-48", "n2-custom-4")
    assert autoscale.served(conn, NOW)["between"]["now"] == {
        "machine_type": "n2-custom-4",
        "slots": None,
        "usd_per_month": None,
    }
    # A saved size that has left Machine prices stands for the VM's own, which the list lacks here: no size to name.
    assert _between(conn, planner, floor="n2-highmem-64") is None
    assert _between(conn, planner, ceiling="n2-highmem-64") is None
    monkeypatch.setattr(sizing, "priced", lambda: [])
    assert _between(conn, planner) is None


@pytest.mark.parametrize(
    ("ceiling", "runs", "wants", "waits"),
    [
        # The largest size a sysadmin set holds the demand and not its spare.
        ("e2-highmem-16", VM, 11, "largest"),
        ("e2-highmem-16", VM, 10, ""),
        # With none set, the largest in Machine prices is the most Muxxy may pick.
        (None, machine.Size("n2-highmem-48", 43), 38, "largest"),
        (None, machine.Size("n2-highmem-48", 43), 37, ""),
        (None, VM, 10, ""),
        (None, VM, 11, "quiet"),
        # A VM that holds more than any size in Machine prices is short of a larger one only past what it holds.
        (None, machine.Size("n2-highmem-64", 60), 52, ""),
        (None, machine.Size("n2-highmem-64", 60), 53, "largest"),
    ],
)
def test_the_page_says_when_no_size_muxxy_may_pick_holds_the_demand_and_its_spare(
    conn, planner, ceiling, runs, wants, waits
):
    planner.settings = {"on": True, "ceiling": ceiling, "spare_percent": 15}
    _vm(conn, runs, NOW - timedelta(days=40))
    _wants(conn, wants)
    _sandbox()
    planner.turn()
    assert autoscale.served(conn, NOW)["waits"] == waits


def test_with_no_largest_size_set_muxxy_moves_the_vm_to_a_larger_one(conn, planner):
    planner.settings = {"on": True, "ceiling": None, "spare_percent": 15}
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 11, days=7)
    assert planner.turn() == "deploy"
    assert _asks(conn) == [("n2-highmem-32", "auto-scaling", True, None)]


def test_the_needs_say_the_size_with_the_switch_off_and_a_failure_with_it_on(conn, planner):
    _vm(conn, VM, NOW - timedelta(days=40))
    _wants(conn, 14, days=7)
    _fails(conn, planner)
    needs = autoscale.needs(conn, planner.now)
    assert needs["due"] is None and needs["sizes"] == []
    assert needs["failed"] == {
        "machine_type": "n2-highmem-32",
        "slots": 28,
        "tries": 3,
        "link": "https://github.com/octo/muxxy/actions/workflows/deploy.yml",
    }
    planner.settings["on"] = False
    needs = autoscale.needs(conn, planner.now)
    assert needs["due"]["machine_type"] == "n2-highmem-32" and needs["failed"] is None


def test_the_needs_name_each_size_limit_to_pick_again(conn, planner):
    _vm(conn, LARGE, NOW - timedelta(days=40))
    _wants(conn, 30)
    planner.settings["ceiling"] = "n2-highmem-32"
    assert planner.turn() == "largest"
    assert _asks(conn) == [] and planner.deploys == []
    [low] = autoscale.needs(conn, NOW)["sizes"]
    assert low == {
        "field": "autoscale_ceiling",
        "machine_type": "n2-highmem-32",
        "slots": 28,
        "slots_needed": 30,
        "spare_percent": 0,
        "slots_with_spare": 30,
        "repeat_days": 2,
    }
    planner.settings.update(ceiling="n2-highmem-64", floor="e2-highmem-4")
    assert [(s["field"], s["slots"]) for s in autoscale.needs(conn, NOW)["sizes"]] == [
        ("autoscale_ceiling", None),
        ("autoscale_floor", None),
    ]


def test_a_largest_size_that_holds_the_demand_and_not_its_spare_is_to_be_picked_again(conn, planner):
    _vm(conn, LARGE, NOW - timedelta(days=40))
    _wants(conn, 25)
    planner.settings.update(ceiling="n2-highmem-32", spare_percent=15)
    planner.turn()
    [low] = autoscale.needs(conn, NOW)["sizes"]
    assert (low["slots"], low["slots_needed"], low["spare_percent"], low["slots_with_spare"]) == (28, 25, 15, 29)
    _wants(conn, 24)
    planner.turn()
    assert autoscale.needs(conn, NOW)["sizes"] == []
