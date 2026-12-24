"""Which server a run's task sandbox goes on, and what happens to the runs of one that stops (scheduler/servers.py,
slots.py and admission.py). No server is called: a stand-in answers for its sandbox agent."""

import asyncio
import logging
from types import TracebackType
from typing import Any, LiteralString

import jsonschema
import pytest
from click.testing import CliRunner
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from meta_harness import cli, clients, db, local_repos, outside, passes, remote
from meta_harness.events.types import by_key
from meta_harness.run_service import run_folders
from meta_harness.run_service.sandbox import CONTROL, Server
from meta_harness.scheduler import holds, servers, slots
from meta_harness.scheduler.client import SchedulerClient, Slot
from meta_harness.scheduler.service import create_app

from .test_admission import Events, Tasks, _admission, migrated, repo  # noqa: F401
from .test_slots import Told, _in_flight, _run, _slot, goals, nothing_recorded, scheduler  # noqa: F401

pytestmark = pytest.mark.db

ONE, TWO = "mh-server-1", "mh-server-2"
COMMIT = "abc123"


@pytest.fixture(autouse=True)
def main_server(nothing_recorded, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """A main server that holds two task sandboxes, on this commit, and the key other servers are called with."""
    monkeypatch.setenv("MH_SERVERS_KEY", "a secret of the main server's, long enough")
    monkeypatch.setenv("MH_MAX_SANDBOXES", "2")
    monkeypatch.setenv("MH_COMMIT", COMMIT)
    _server(CONTROL, room=2, address=None)


def _server(name: str, answered: float | None = 0, **columns: Any) -> None:
    """A server's row. answered: how many seconds ago it last answered a look."""
    row = {"address": "10.10.1.2", "room": 7, "commit": COMMIT, "ready": True, "emptying_at": None, "removed_at": None}
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM scheduler.server WHERE name = %s", (name,))
        conn.execute(
            "INSERT INTO scheduler.server (name, address, room, commit, ready, emptying_at, removed_at, answered_at) "
            "VALUES (%(name)s, %(address)s, %(room)s, %(commit)s, %(ready)s, %(emptying_at)s, %(removed_at)s, "
            "now() - make_interval(secs => %(answered)s))",
            {**row, **columns, "name": name, "answered": answered},
        )


def _set(name: str, what: LiteralString) -> None:
    with db.connect(autocommit=True) as conn:
        conn.execute(f"UPDATE scheduler.server SET {what} WHERE name = %s", (name,))


def _row(name: str) -> dict[str, Any]:
    with db.connect(autocommit=True) as conn, conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute("SELECT * FROM scheduler.server WHERE name = %s", (name,)).fetchone()
    assert row is not None
    return row


def _hold(server: str, count: int, name: str = "held") -> None:
    """Slots of no task, held on this server."""
    for n in range(count):
        slots.ask(f"{name}-{server}-{n}")
        with db.connect(autocommit=True) as conn:
            conn.execute(
                "UPDATE scheduler.sandbox_slot SET server = nullif(%s, %s) WHERE run_id = %s",
                (server, CONTROL, f"{name}-{server}-{n}"),
            )


def _on(run_id: str) -> str:
    """The server the run holds its slot on."""
    row = _slot(run_id)
    assert row["given_at"] is not None, f"{run_id} still waits"
    return row["server"] or CONTROL


# Who gets a run.


@pytest.mark.parametrize(
    ("one", "goes_to"),
    [
        pytest.param({}, ONE, id="the most free places"),
        pytest.param({"room": 2}, CONTROL, id="as many free, so the main server"),
        pytest.param({"room": 9, "ready": False}, CONTROL, id="not ready"),
        pytest.param({"room": 9, "answered": 61}, CONTROL, id="no answer for a minute"),
        pytest.param({"room": 9, "answered": None}, CONTROL, id="it never answered"),
        pytest.param({"room": 9, "commit": "older"}, CONTROL, id="another commit than the main server's"),
        pytest.param({"room": 9, "emptying_at": "2027-01-01"}, CONTROL, id="being removed"),
        pytest.param({"room": 9, "removed_at": "2027-01-01"}, CONTROL, id="removed"),
    ],
)
async def test_a_run_goes_to_the_ready_server_with_the_most_free_places(repo, goals, one, goes_to):  # noqa: F811
    """A task's first run, and a run in flight that waited for its slot, by the same rule."""
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=9)
    fixing = await _in_flight(tasks, admission, started, repo, "g-ana")
    _server(ONE, **one)
    assert _run(fixing, 2) is False
    _hold(TWO, 1)
    await admission.pass_once()
    assert _on(f"{fixing}:run-2") == goes_to
    slots.release(f"{fixing}:run-2")

    first = tasks.add(repo, goal_id="g-ana")
    await admission.pass_once()

    assert _run(first, 1) is True and _on(f"{first}:run-1") == goes_to, "it takes over the slot kept with its server"


async def test_no_server_gets_a_run_while_the_main_servers_commit_is_not_known(repo):  # noqa: F811
    _server(CONTROL, room=2, address=None, commit="")
    _server(ONE, commit="")
    assert servers.places({}, 9).best() == CONTROL


async def test_each_run_counts_before_the_next_is_placed_and_a_full_server_gets_none(repo, goals):  # noqa: F811
    tasks = Tasks()
    _server(ONE, room=3)
    admission, _ = _admission(tasks, goals, max_running=5)
    queued = [tasks.add(repo, goal_id="g-ana") for _ in range(6)]

    result = await admission.pass_once()

    assert result.started == queued[:5]
    assert [_on(task_id) for task_id in queued[:5]] == [ONE, CONTROL, ONE, CONTROL, ONE]
    with db.connect(autocommit=True) as conn:
        hold = holds.get(conn, queued[5])
    assert hold and hold["kind"] == "system_parallel" and hold["detail"] == {"sandboxes": 5}


async def test_a_run_waits_while_the_only_free_places_are_on_a_server_that_takes_none(repo, goals):  # noqa: F811
    """The limit still counts a server that answers and is not ready, so the hold says what is in use."""
    tasks = Tasks()
    _server(ONE, ready=False)
    _hold(CONTROL, 2)
    admission, started = _admission(tasks, goals, max_running=9)
    task_id = tasks.add(repo, goal_id="g-ana")

    result = await admission.pass_once()

    assert (
        started == [] and result.held[task_id] == "Both task sandboxes are in use. This task starts when one is free."
    )


async def test_a_smoke_task_and_an_ask_that_cannot_wait_get_the_main_server(repo, scheduler):  # noqa: F811
    _server(ONE)
    tasks = Tasks()
    admission, _ = _admission(tasks, max_running=9)
    smoke = tasks.add(str(local_repos.smoke_repo()))
    tasks.tasks[smoke]["task_type"] = "smoke"
    await admission.pass_once()
    assert _run(smoke, 1) and _on(f"{smoke}:run-1") == CONTROL
    assert _run(smoke, 2) is False
    await admission.pass_once()
    assert _on(f"{smoke}:run-2") == CONTROL

    assert scheduler.ask_slot("t-1-base", "t-1") == Slot(True, None)


def test_places_held_on_a_lost_server_take_none_elsewhere():
    """The main server holds two, and so does each other server. The policy allows as many as the servers hold."""
    held = {CONTROL: 1, ONE: 2, TWO: 1}
    _server(TWO, room=2)
    _server(ONE, room=2, ready=False, answered=61)
    assert servers.places(held, 4).free == 2, "of the four places, two are held on servers that answer"
    assert servers.places(held, 3).free == 1, "nor of a policy that allows fewer: nothing runs on a lost one"

    _set(ONE, "answered_at = now()")
    assert servers.places(held, 6).free == 2, "a server that answers and is not ready still counts, with its runs"


def test_a_policy_under_the_servers_room_counts_the_runs_of_a_server_being_removed():
    held = {ONE: 2}
    _server(ONE, emptying_at="2027-01-01")
    _server(TWO, room=2)
    assert servers.places(held, 4).free == 4, "its room is out of the four, and so are its runs"
    assert servers.places(held, 3).free == 1, "three at once is three, wherever they are"


def test_a_main_server_that_is_not_ready_takes_a_run_only_when_no_other_can():
    _server(CONTROL, room=2, address=None, ready=False)
    _server(ONE, room=1)
    places = servers.places({}, 3)
    assert places.best() == ONE
    places.take(ONE)
    assert places.best() == CONTROL, "as it always did"


# What the scheduler tells the run service.


async def test_the_lease_steps_ask_says_which_server_the_run_was_placed_on(repo, goals, scheduler):  # noqa: F811
    _server(ONE)
    tasks = Tasks()
    admission, _ = _admission(tasks, goals, max_running=9)
    task_id = tasks.add(repo, goal_id="g-ana")
    await admission.pass_once()

    placed = Slot(True, Server(ONE, "10.10.1.2"))
    assert scheduler.ask_slot(f"{task_id}:run-1", task_id, task_id, may_wait=True) == placed
    assert scheduler.ask_slot(f"{task_id}:run-1", task_id) == placed
    assert scheduler.ask_slot(f"{task_id}:run-2", task_id, task_id, may_wait=True) == Slot(False)


def test_a_scheduler_from_before_other_servers_does_not_say_where_the_sandbox_goes(scheduler: SchedulerClient):  # noqa: F811
    class Old:
        def post(self, path: str, json: dict[str, Any]) -> dict[str, Any]:
            return {"given": True}

    scheduler.http = Old()  # type: ignore[assignment]
    assert scheduler.ask_slot("t-1:run-1") == Slot(True, None, placed=False)


# A server that stops.


async def _placed_on(server: str, tasks: Tasks, admission: Any, started: list[str], repo_name: str) -> str:
    """A task in flight whose second run holds its slot on this server."""
    task_id = await _in_flight(tasks, admission, started, repo_name, "g-ana")
    assert _run(task_id, 2) is False
    await admission.pass_once()
    assert _on(f"{task_id}:run-2") == server
    return task_id


async def test_a_run_whose_server_stopped_is_next_in_line_and_goes_to_another(repo, goals, scheduler):  # noqa: F811
    tasks, told, events = Tasks(), Told(), Events()
    admission, started = _admission(tasks, goals, events=events, max_running=9, tell_given=told)
    waiting = await _in_flight(tasks, admission, started, repo, "g-ana")
    _server(ONE)
    moved = await _placed_on(ONE, tasks, admission, started, repo)
    run_id = f"{moved}:run-2"
    _hold(CONTROL, 1)
    assert _run(waiting, 2) is False
    _set(ONE, "ready = false, answered_at = now() - interval '61 seconds'")

    lease = scheduler.ask_slot(run_id, moved)
    assert lease.server == Server(ONE, "10.10.1.2"), "a Lease step tried again goes on where its sandbox may be"
    assert _run(moved, 2) is False, "its workflow asks as the run is taken up again"
    assert slots.standing().waiting[0] == slots.WaitingRun(run_id, moved, moved, was_on=ONE)
    assert _run(moved, 2) is False and _slot(run_id)["server"] == ONE, "asked again, it waits as before"
    told.given.clear()
    await admission.pass_once()

    assert _on(run_id) == CONTROL and told.given == [(moved, run_id)], "it asked after the other, and comes first"
    assert not _slot(f"{waiting}:run-2")["given_at"]
    ((payload, task_id),) = [(p, t) for kind, p, t in events.emitted if kind == "run_moved"]
    jsonschema.validate(payload, by_key()[("run_moved", 1)].json_schema)
    assert (payload["from_server"], payload["to_server"], task_id) == (ONE, CONTROL, moved)
    assert payload["said"]["text"] == (
        "The server this run was on stopped, so Muxxy started the run again on another one."
    )


@pytest.mark.parametrize(
    "state",
    [
        pytest.param("answered_at = now() - interval '59 seconds', ready = false", id="silent for less than a minute"),
        pytest.param("answered_at = now() - interval '61 seconds'", id="not asked since the scheduler was down"),
        pytest.param("ready = false, why = 'its disk is almost full'", id="it answers that it is not ready"),
    ],
)
async def test_a_run_stays_on_a_server_that_is_not_lost(repo, goals, state):  # noqa: F811
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=9)
    _server(ONE)
    task_id = await _placed_on(ONE, tasks, admission, started, repo)
    _set(ONE, state)
    assert _run(task_id, 2) is True and _on(f"{task_id}:run-2") == ONE


async def test_a_moved_run_never_goes_back_to_the_server_it_was_on(repo, goals):  # noqa: F811
    """What it left there is removed once that server is back, which must not take the run's new sandbox with it."""
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=9)
    _server(ONE)
    task_id = await _placed_on(ONE, tasks, admission, started, repo)
    _set(ONE, "ready = false, answered_at = now() - interval '61 seconds'")
    assert _run(task_id, 2) is False
    _set(ONE, "ready = true, answered_at = now()")
    _hold(CONTROL, 2)

    await admission.pass_once()
    assert _slot(f"{task_id}:run-2")["given_at"] is None, "it waits, though its old server has free places"
    _server(TWO, room=1)
    await admission.pass_once()
    assert _on(f"{task_id}:run-2") == TWO


async def test_a_slot_kept_on_a_server_that_stopped_is_not_taken_over(repo, goals):  # noqa: F811
    tasks = Tasks()
    _server(ONE)
    admission, _ = _admission(tasks, goals, max_running=9)
    task_id = tasks.add(repo, goal_id="g-ana")
    await admission.pass_once()
    _set(ONE, "ready = false, answered_at = now() - interval '61 seconds'")

    assert _run(task_id, 1) is False
    await admission.pass_once()
    assert _on(f"{task_id}:run-1") == CONTROL


def test_a_moved_run_of_a_task_the_scheduler_did_not_start_goes_to_the_main_server_at_once():
    """Its task holds no lock, so it waits for no pass."""
    events = Events()
    admission, _ = _admission(Tasks(), events=events)
    _server(ONE)
    _hold(ONE, 1, name="run")
    _set(ONE, "removed_at = now()")
    run_id = f"run-{ONE}-0"

    with TestClient(create_app(admission, interval=0, operator_keys={}, service_keys={"svc": "service"})) as client:
        client.headers["Authorization"] = "Bearer svc"
        for _ in range(2):
            answer = client.post("/v1/slots", json={"run_id": run_id, "may_wait": True})
            assert answer.json() == {"given": True, "server": None}

    assert _on(run_id) == CONTROL
    ((kind, payload, _),) = events.emitted
    assert (kind, payload["from_server"], payload["to_server"]) == ("run_moved", ONE, CONTROL), "told once"


def test_a_run_that_starts_again_after_its_release_is_placed_anew():
    _server(ONE)
    _hold(ONE, 1, name="run")
    run_id = f"run-{ONE}-0"
    slots.release(run_id)
    again = slots.ask(run_id)
    assert again["given_at"] and _on(run_id) == CONTROL
    assert again["moved_from"] is None, "its server did not stop"


# A task sandbox that does not start.


async def test_a_server_a_sandbox_did_not_start_on_gets_no_run_for_a_while(repo, goals, scheduler, agents, caplog):  # noqa: F811
    tasks, events = Tasks(), Events()
    admission, started = _admission(tasks, goals, events=events, max_running=9)
    _server(ONE)
    task_id = await _placed_on(ONE, tasks, admission, started, repo)
    run_id = f"{task_id}:run-2"

    scheduler.start_failed(run_id, "mh-server-1: docker run failed")

    assert _row(ONE)["why"] == "a task sandbox did not start on it: mh-server-1: docker run failed"
    (told,) = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert vars(told)["problem"] == "outside" and f"did not start on server {ONE}" in told.getMessage()
    assert _run(task_id, 2) is False, "the run gave its place there up"
    await servers.look({})
    assert _row(ONE)["ready"] is False, "it says it is ready, as it did before"
    assert _row(ONE)["why"].endswith("docker run failed")
    await admission.pass_once()
    assert _on(run_id) == CONTROL
    assert not [kind for kind, *_ in events.emitted if kind == "run_moved"], "its server did not stop"

    _set(ONE, "start_failed_at = now() - interval '5 minutes'")
    await servers.look({})
    assert (_row(ONE)["ready"], _row(ONE)["why"], _row(ONE)["start_failed_at"]) == (True, "", None)


def test_a_failed_start_of_a_run_that_is_on_the_main_server_marks_no_server(scheduler):  # noqa: F811
    _server(ONE)
    scheduler.ask_slot("t-1:run-1")
    scheduler.start_failed("t-1:run-1", "docker run failed")
    scheduler.start_failed("t-2:run-1", "docker run failed " * 1000)
    assert _row(ONE)["ready"] and _row(CONTROL)["ready"] and _on("t-1:run-1") == CONTROL


# The look.


class Agents:
    """The sandbox agents of the added servers: what each answers, and the runs each was told of."""

    def __init__(self) -> None:
        self.found = {
            "ready": True,
            "why": "",
            "room": 7,
            "machine_type": "e2-highmem-8",
            "commit": COMMIT,
            "disk_free_bytes": 80,
            "disk_bytes": 100,
        }
        # What a server answers in place of that, or the error a call of it ends with.
        self.answers: dict[str, dict[str, Any] | Exception] = {}
        self.told: dict[str, list[str]] = {}

    def __call__(self, server: Server, policy: object = None) -> "_Asked":
        return _Asked(self, server)


class _Asked:
    def __init__(self, agents: Agents, server: Server) -> None:
        self.agents, self.server = agents, server

    async def __aenter__(self) -> "_Asked":
        return self

    async def __aexit__(
        self, kind: type[BaseException] | None, err: BaseException | None, trace: TracebackType | None
    ) -> None:
        return None

    async def look(self, runs: list[str]) -> dict[str, Any]:
        self.agents.told[self.server.name] = runs
        answer = self.agents.answers.get(self.server.name, {})
        if isinstance(answer, Exception):
            raise answer
        return {**self.agents.found, **answer}


@pytest.fixture
def agents(monkeypatch: pytest.MonkeyPatch) -> Agents:
    made = Agents()
    monkeypatch.setattr(clients, "sandbox_agent", made)
    return made


async def _look() -> None:
    await servers.look(slots.placed())


NO_ANSWER = remote.Unreachable("task sandbox agent", "POST /v1/look")


async def test_a_look_keeps_what_each_server_says_and_tells_it_its_runs(agents):
    _server(ONE, room=None, commit="", ready=False, answered=None)
    _server(TWO, removed_at="2027-01-01")
    _hold(ONE, 2)
    _hold(CONTROL, 1)
    slots.keep("t-9", ONE)
    slots.ask("gone")
    slots.release("gone")

    await _look()

    assert agents.told == {ONE: [f"held-{ONE}-0", f"held-{ONE}-1"]}, "a removed server is not asked"
    row = _row(ONE)
    assert row.pop("answered_at") is not None and row.pop("created_at") is not None
    assert row == {
        "name": ONE,
        "address": "10.10.1.2",
        "machine_type": "e2-highmem-8",
        "room": 7,
        "commit": COMMIT,
        "ready": True,
        "why": "",
        "disk_free_bytes": 80,
        "disk_bytes": 100,
        "start_failed_at": None,
        "emptying_at": None,
        "removed_at": None,
    }


async def test_a_server_gets_runs_from_the_first_look_that_finds_it_ready_until_it_is_removed(agents):
    servers.add(ONE, "10.10.1.2")
    assert servers.places({}, 9).best() == CONTROL
    await _look()
    assert servers.places({}, 9).best() == ONE

    servers.remove(ONE)
    servers.remove(CONTROL)
    agents.told.clear()
    await _look()
    assert agents.told == {} and servers.places({}, 9).best() == CONTROL and _row(CONTROL)["removed_at"] is None

    servers.add(ONE, "10.10.1.9")
    assert servers.places({}, 9).best() == CONTROL, "made again, it is looked at first"
    await _look()
    assert servers.places({}, 9).best() == ONE and _row(ONE)["address"] == "10.10.1.9"


def test_the_scheduler_does_not_start_with_a_key_someone_could_guess(monkeypatch):
    monkeypatch.setenv("MH_SERVERS_KEY", "too short")
    stopped = CliRunner().invoke(cli.main, ["scheduler", "admit"])
    assert stopped.exit_code == 1 and "MH_SERVERS_KEY has fewer than 32 characters" in stopped.output


async def test_the_scheduler_looks_at_the_servers_every_15_seconds(agents, monkeypatch):
    _server(ONE)
    _hold(ONE, 1)
    turns: dict[str, tuple[float, Any]] = {}
    monkeypatch.setattr(passes, "every", lambda name, seconds, turn, **_: turns.update({name: (seconds, turn)}))
    admission, _ = _admission(Tasks())
    app = create_app(admission, interval=3, operator_keys={}, service_keys={})
    async with app.router.lifespan_context(app):
        seconds, turn = turns["server look"]
        assert seconds == 15
        await turn()
        assert agents.told == {ONE: [f"held-{ONE}-0"]}

        agents.told.clear()
        monkeypatch.setattr(slots, "placed", lambda: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            await turn()
    assert agents.told == {}, "a server told of no run would remove them all, so none is asked"


async def test_the_scheduler_fills_the_main_servers_row_itself(agents, monkeypatch):
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM scheduler.server")
    disk = (50, 100)
    monkeypatch.setattr(run_folders, "disk", lambda: disk)
    await _look()
    row = _row(CONTROL)
    assert (row["address"], row["room"], row["commit"], row["ready"], row["why"]) == (None, 2, COMMIT, True, "")
    assert (row["disk_free_bytes"], row["disk_bytes"]) == disk and row["answered_at"] is not None

    disk = (14, 100)
    await _look()
    assert (_row(CONTROL)["ready"], _row(CONTROL)["why"]) == (False, "its disk is almost full")

    for _ in range(outside.GIVE_UPS):
        outside.gave_up("sandbox_host", "docker run failed")
    await _look()
    assert _row(CONTROL)["why"] == "task sandboxes do not start on it"


async def test_a_server_that_stops_answering_is_told_once_by_name_and_stops_no_other(agents, caplog):
    _server(ONE)
    _server(TWO)
    agents.answers[ONE] = NO_ANSWER
    await _look()
    assert (_row(ONE)["ready"], _row(ONE)["why"], _row(TWO)["ready"]) == (False, servers.NO_ANSWER, True)
    assert not caplog.records, "one look that fails is told to nobody"

    _set(ONE, "answered_at = now() - interval '61 seconds'")
    await _look()
    await _look()

    (told,) = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert told.levelno == logging.ERROR and vars(told)["problem"] == "outside"
    assert told.getMessage().startswith(f"server {ONE} has not answered for a minute")
    assert _row(ONE)["room"] == 7, "what it held is kept for when it is back"

    del agents.answers[ONE]
    await _look()
    assert _row(ONE)["ready"]


async def test_a_look_that_takes_too_long_counts_as_no_answer(agents, monkeypatch):
    monkeypatch.setattr(servers, "ANSWER_WITHIN", 0.0)
    _server(ONE)

    async def slow(self: _Asked, runs: list[str]) -> dict[str, Any]:
        await asyncio.Event().wait()
        raise AssertionError("never")

    monkeypatch.setattr(_Asked, "look", slow)
    await _look()
    assert (_row(ONE)["ready"], _row(ONE)["why"]) == (False, servers.NO_ANSWER)


async def test_a_server_that_says_it_is_not_ready_is_told_once_by_name_with_why(agents, caplog):
    _server(ONE)
    agents.answers[ONE] = {"ready": False, "why": "its disk is almost full"}
    await _look()
    await _look()

    (told,) = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert f"server {ONE} is not ready" in told.getMessage() and "its disk is almost full" in told.getMessage()
    assert (_row(ONE)["ready"], _row(ONE)["why"]) == (False, "its disk is almost full")
    assert servers.places({}, 9).best() == CONTROL


# How many at once.


def test_the_room_of_the_added_servers_is_of_those_that_answer_and_of_all():
    assert servers.added_room() == (0, 0), "the main server's is not in it"
    _server(ONE)
    _server(TWO, room=5, answered=61)
    _server("mh-server-3", room=3, emptying_at="2027-01-01")
    _server("mh-server-4", room=9, removed_at="2027-01-01")
    _server("mh-server-5", room=None, ready=False, answered=None)
    assert servers.added_room() == (7, 15)


def test_a_deployment_with_no_key_for_other_servers_reads_none(monkeypatch):
    _server(ONE)
    monkeypatch.delenv("MH_SERVERS_KEY")
    monkeypatch.setattr(db, "session", lambda *a, **k: pytest.fail("the store was read"))
    assert servers.added_room() == (0, 0)
