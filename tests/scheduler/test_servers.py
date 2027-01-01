"""Which server a run's task sandbox goes on, and what happens to the runs of one that stops (scheduler/servers.py,
slots.py and admission.py). No server is called: a stand-in answers for its sandbox agent."""

import asyncio
import itertools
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
from meta_harness.run_service.shared import base_checks_id_for, run_id_for, workflow_id_for
from meta_harness.scheduler import holds, servers, slots
from meta_harness.scheduler.client import SchedulerClient, Slot
from meta_harness.scheduler.service import create_app

from .served import ADMISSION, LOOK, Heard, hear, serving
from .test_admission import LATER, Events, Tasks, _admission, migrated, repo  # noqa: F401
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


def _runs(server: str, count: int, name: str = "held") -> list[str]:
    return [f"{name}-{server}-{n}:run-1" for n in range(count)]


def _hold(server: str, count: int, name: str = "held") -> list[str]:
    """Slots of no task, held on this server."""
    runs = _runs(server, count, name)
    for run_id in runs:
        slots.ask(run_id)
        with db.connect(autocommit=True) as conn:
            conn.execute(
                "UPDATE scheduler.sandbox_slot SET server = nullif(%s, %s) WHERE run_id = %s",
                (server, CONTROL, run_id),
            )
    return runs


def _held(**counts: int) -> dict[str, list[str]]:
    """What an admission pass reads of the places held on the main server, on ONE and on TWO."""
    names = {"main": CONTROL, "one": ONE, "two": TWO}
    return {names[server]: _runs(names[server], count) for server, count in counts.items()}


# What a server is once every look at it has failed for a minute, and how the row of one that fails now stands.
LOST: LiteralString = (
    "ready = false, answered_at = now() - interval '76 seconds', silent_since = now() - interval '61 seconds', "
    "silent_at = now()"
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


async def test_a_tasks_issue_is_looked_at_only_once_a_server_has_a_place_for_it(repo, goals):  # noqa: F811
    """A task that starts again, and that the last pass had no time to look at."""
    tasks = Tasks()
    _server(ONE, ready=False)
    held = _hold(CONTROL, 2)
    admission, started = _admission(tasks, goals, max_running=9)
    task_id = tasks.add(repo, goal_id="g-ana")
    tasks.tasks[task_id]["updated_at"] = LATER
    admission._unreached = [task_id]

    await admission.pass_once()
    assert (started, goals.refreshed) == ([], []), "the limit has room, and no server has"

    slots.release(held[0])
    _server(ONE)
    await admission.pass_once()
    assert started == [task_id] and [looked for looked, _, _ in goals.refreshed] == [task_id]
    assert _on(task_id) == ONE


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
    held = _held(main=1, one=2, two=1)
    _server(TWO, room=2)
    _server(ONE, room=2)
    _set(ONE, LOST)
    assert servers.places(held, 4).free == 2, "of the four places, two are held on servers that answer"
    assert servers.places(held, 3).free == 1, "nor of a policy that allows fewer: nothing runs on a lost one"

    _set(ONE, "answered_at = now(), silent_since = NULL, silent_at = NULL")
    assert servers.places(held, 6).free == 2, "a server that answers and is not ready still counts, with its runs"


def test_a_policy_under_the_servers_room_counts_the_runs_of_a_server_being_removed():
    held = _held(one=2)
    _server(ONE, emptying_at="2027-01-01")
    _server(TWO, room=2)
    assert servers.places(held, 4).free == 4, "its room is out of the four, and so are its runs"
    assert servers.places(held, 3).free == 1, "three at once is three, wherever they are"


@pytest.mark.parametrize("first_run", [False, True])
async def test_a_run_lands_on_no_server_that_was_to_go_since_the_pass_picked_it(repo, goals, monkeypatch, first_run):  # noqa: F811
    """A person pressed Remove, or auto-scaling asked for fewer, between the pass's look and the slot it gave."""
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=9)
    task_id = await _in_flight(tasks, admission, started, repo, "g-ana")
    _server(ONE)
    name = "keep" if first_run else "give"
    real = getattr(slots, name)

    def removed_first(run_id: str, server: str = CONTROL) -> Any:
        assert server == ONE, "the pass picked it"
        with db.connect(autocommit=True) as conn:
            servers.keep_only(conn, ())
        return real(run_id, server)

    if first_run:
        task_id = tasks.add(repo, goal_id="g-ana", paths=["docs"])
    else:
        assert _run(task_id, 2) is False
    with monkeypatch.context() as pressed:
        pressed.setattr(slots, name, removed_first)
        await admission.pass_once()
    run = 1 if first_run else 2
    assert _run(task_id, run) is False, "it waits on"
    with db.connect(autocommit=True) as conn:
        assert servers.emptied(conn), "so the deploy may remove the server"
    await admission.pass_once()
    assert _on(f"{task_id}:run-{run}") == CONTROL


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
    _set(ONE, LOST)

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
        "This run's server stopped or was removed. Muxxy starts the run again by itself on another server, from the "
        "files it had at the start."
    )


@pytest.mark.parametrize(
    "state",
    [
        pytest.param(
            "ready = false, answered_at = now() - interval '74 seconds', silent_since = now() - interval '59 seconds', "
            "silent_at = now()",
            id="its looks have failed for less than a minute",
        ),
        pytest.param(
            "ready = false, answered_at = now() - interval '10 minutes', silent_since = now() - interval '9 minutes', "
            "silent_at = now() - interval '9 minutes'",
            id="one look failed, and then the scheduler was down",
        ),
        pytest.param(
            "ready = false, why = 'its disk is almost full', answered_at = now() - interval '10 minutes'",
            id="not ready, and its last answer is old",
        ),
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
    _set(ONE, LOST)
    assert _run(task_id, 2) is False
    _server(ONE)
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
    _set(ONE, LOST)

    assert _run(task_id, 1) is False
    await admission.pass_once()
    assert _on(f"{task_id}:run-1") == CONTROL


def test_a_moved_run_of_a_task_the_scheduler_did_not_start_goes_to_the_main_server_at_once():
    """Its task holds no lock, so it waits for no pass."""
    events = Events()
    admission, _ = _admission(Tasks(), events=events)
    _server(ONE)
    [run_id] = _hold(ONE, 1)
    _set(ONE, "removed_at = now()")

    with TestClient(create_app(admission, operator_keys={}, service_keys={"svc": "service"})) as client:
        client.headers["Authorization"] = "Bearer svc"
        for _ in range(2):
            answer = client.post("/v1/slots", json={"run_id": run_id, "may_wait": True})
            assert answer.json() == {"given": True, "server": None}

    assert _on(run_id) == CONTROL
    assert [kind for kind, *_ in events.emitted] == ["sandbox_slot_asked", "run_moved"], "each told once"
    moved = events.emitted[1][1]
    assert (moved["from_server"], moved["to_server"]) == (ONE, CONTROL)


def test_a_run_that_starts_again_after_its_release_is_placed_anew():
    _server(ONE)
    [run_id] = _hold(ONE, 1)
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

    scheduler.start_failed(run_id, "mh-server-1: docker run failed", servers_fault=True)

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
    scheduler.start_failed("t-1:run-1", "docker run failed", servers_fault=True)
    scheduler.start_failed("t-2:run-1", "docker run failed " * 1000, servers_fault=True)
    assert _row(ONE)["ready"] and _row(CONTROL)["ready"] and _on("t-1:run-1") == CONTROL


async def test_a_run_goes_to_another_server_than_the_one_it_did_not_start_on(repo, goals, scheduler, caplog):  # noqa: F811
    """The cause was the run's own, so its server still gets other runs, and has the most free places."""
    tasks, told = Tasks(), Told()
    admission, started = _admission(tasks, goals, max_running=99, tell_given=told)
    _server(ONE)
    task_id = await _placed_on(ONE, tasks, admission, started, repo)
    run_id = f"{task_id}:run-2"
    others = _hold(CONTROL, 2)

    scheduler.start_failed(run_id, "docker run failed", servers_fault=False)

    assert _row(ONE)["ready"] and not caplog.records and servers.places({}, 9).best() == ONE
    assert _run(task_id, 2) is False
    assert [run for run in slots.standing().waiting if run.run_id == run_id][0].not_on == [ONE]
    await admission.pass_once()
    assert not _slot(run_id)["given_at"], "it waits, though that server has free places"
    slots.release(others[0])
    await admission.pass_once()
    assert _on(run_id) == CONTROL

    slots.release(run_id)
    assert _run(task_id, 2) is False and _slot(run_id)["not_on"] == [], "it may go there for a later sandbox"


async def test_a_run_never_goes_back_to_a_server_it_did_not_start_on(repo, goals, scheduler):  # noqa: F811
    """A cause of its own would send it from one to the next and back, until its starts are used up."""
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=99)
    _server(ONE)
    task_id = await _placed_on(ONE, tasks, admission, started, repo)
    _server(TWO, room=5)
    for goes_to in (TWO, CONTROL):
        scheduler.start_failed(f"{task_id}:run-2", "docker run failed", servers_fault=False)
        await admission.pass_once()
        assert _on(f"{task_id}:run-2") == goes_to


# No more than its room.


async def test_what_a_run_left_on_a_server_takes_a_place_there_until_it_is_gone(agents):
    """A server that was lost answers again with the sandbox of each run that moved still on it."""
    _server(ONE, room=3)
    [stays] = _hold(ONE, 1)
    agents.found["room"] = 3
    agents.answers[ONE] = {"holds": [stays, *_runs(ONE, 2, "moved")]}

    def goes_to() -> str | None:
        return servers.places(slots.standing().on, 99).best(CONTROL)

    assert goes_to() == ONE
    await _look()
    assert goes_to() is None, "one place is held, and two are taken by what runs left"
    agents.answers[ONE] = {"holds": [stays, *_runs(ONE, 1, "moved")]}
    await _look()
    assert goes_to() == ONE, "a run that holds a place and has its sandbox there counts once"
    _hold(ONE, 1, "new")
    assert goes_to() is None, "the new run's own sandbox is not among those of the last look"

    # Neither an agent from before this field nor one whose Docker does not answer says what is there.
    for says in ({}, {"holds": None}):
        agents.answers[ONE] = says
        await _look()
        assert _row(ONE)["ready"] and _row(ONE)["holds"] is None and goes_to() == ONE


@pytest.mark.parametrize("ends", ("released", "did not start"))
async def test_a_place_given_back_is_free_once_a_look_says_that_nothing_is_there(scheduler, agents, ends):  # noqa: F811
    """The workflow gives the place of a run on another server back whether or not its sandbox could be removed."""
    _server(ONE, room=1)
    agents.found["room"] = 1
    [run_id] = _hold(ONE, 1)

    if ends == "released":
        scheduler.release_slot(run_id)
    else:
        scheduler.start_failed(run_id, "docker run failed", servers_fault=False)

    assert servers.places(slots.standing().on, 99).best(CONTROL) is None
    await _look()
    assert servers.places(slots.standing().on, 99).best(CONTROL) == ONE
    scheduler.release_slot(run_id)
    assert servers.places(slots.standing().on, 99).best(CONTROL) == ONE, "given back a second time, it took none"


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
    slots.release(_hold(ONE, 1, "gone")[0])

    await _look()

    assert agents.told == {ONE: _runs(ONE, 2)}, "a removed server is not asked"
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
        "holds": None,
        "silent_since": None,
        "silent_at": None,
        "start_failed_at": None,
        "emptying_at": None,
        "removed_at": None,
        # Kept as a change is told, which the scheduler does after the look.
        "state": None,
        "unready_since": None,
    }


async def test_a_look_names_no_run_that_waits_to_move_so_what_it_left_is_removed(repo, goals, agents):  # noqa: F811
    tasks = Tasks()
    admission, started = _admission(tasks, goals, max_running=9)
    _server(ONE)
    task_id = await _placed_on(ONE, tasks, admission, started, repo)
    await _look()
    assert agents.told == {ONE: [f"{task_id}:run-2"]}
    _set(ONE, LOST)
    assert _run(task_id, 2) is False
    await _look()
    assert agents.told == {ONE: []}


async def test_a_look_names_only_ids_that_an_agent_takes(agents):
    """An agent refuses the whole look for one other id, and would then read as a server that stopped."""
    _server(ONE)
    slots.keep("t-0123456789ab", ONE)
    assert slots.standing().on[ONE] == {"t-0123456789ab"}, "kept for a first run, under its task's id"
    checks = base_checks_id_for("t-1")
    assert slots.ask(checks, "t-1")["server"] is None, "base checks are on the main server"
    with db.connect(autocommit=True) as conn:
        # Nor when a row says otherwise.
        conn.execute("UPDATE scheduler.sandbox_slot SET server = %s WHERE run_id = %s", (ONE, checks))
    taken = [run_id_for("t-1", 1), run_id_for(workflow_id_for("sample"), 2)]
    for run_id in taken:
        slots.ask(run_id)
        with db.connect(autocommit=True) as conn:
            conn.execute("UPDATE scheduler.sandbox_slot SET server = %s WHERE run_id = %s", (ONE, run_id))
    await _look()
    assert agents.told == {ONE: sorted(taken)}


async def test_a_server_gets_runs_from_the_first_look_that_finds_it_ready_until_it_is_removed(agents):
    assert servers.add(ONE, "10.10.1.2") is True
    assert servers.places({}, 9).best() == CONTROL
    await _look()
    assert servers.places({}, 9).best() == ONE

    servers.remove(ONE)
    servers.remove(CONTROL)
    agents.told.clear()
    await _look()
    assert agents.told == {} and servers.places({}, 9).best() == CONTROL and _row(CONTROL)["removed_at"] is None

    # Made again under its name, it has nothing of the one before: that was silent, being emptied and full.
    servers.add(TWO, "10.10.1.9")
    fresh = {**_row(TWO), "name": ONE}
    servers.remove(TWO)
    _set(ONE, "start_failed_at = now(), why = 'a task sandbox did not start on it', holds = '{a,b}'")
    _set(ONE, "emptying_at = now(), silent_since = now(), silent_at = now(), machine_type = 'e2-old', disk_bytes = 1")
    assert _row(ONE)["ready"], "it was ready as it was removed"
    assert servers.add(ONE, "10.10.1.9") is True
    row = _row(ONE)
    assert row.pop("created_at") > fresh.pop("created_at") and row == fresh
    assert not row["ready"] and servers.places({}, 9).best() == CONTROL, "it is looked at first"
    await _look()
    assert servers.places({}, 9).best() == ONE and _row(ONE)["address"] == "10.10.1.9"


def test_adding_a_server_that_is_there_changes_nothing_of_it():
    """Runs may be on it, and a cleared row would take their server away under them."""
    _server(ONE, emptying_at="2027-01-01")
    for name in (ONE, CONTROL):
        before = _row(name)
        assert servers.add(name, "10.10.9.9") is False
        assert _row(name) == before


def test_the_scheduler_does_not_start_with_a_key_someone_could_guess(monkeypatch):
    monkeypatch.setenv("MH_SERVERS_KEY", "too short")
    stopped = CliRunner().invoke(cli.main, ["scheduler", "admit"])
    assert stopped.exit_code == 1 and "MH_SERVERS_KEY has fewer than 32 characters" in stopped.output


async def test_the_scheduler_looks_at_the_servers_every_15_seconds_while_there_is_one(agents, monkeypatch):
    """A server that stops tells nobody, so each added one is asked on a pace. With none, nothing asks a server."""
    admission, _ = _admission(Tasks(), events=Heard())
    async with serving(admission, monkeypatch) as waiting:
        await waiting.on(ADMISSION)
        await passes.settled()
        assert await waiting.on(LOOK) is None and agents.told == {}
        before = passes.status(LOOK).by_event
        for said in ({"state": "ready"}, {"state": "not_answering"}):
            hear("server_state_changed", {"server": ONE, **said})
        await passes.settled()
        assert passes.status(LOOK).by_event == before, "a look found those changes itself"

        # A deploy's command adds one, and tells it.
        servers.add(ONE, "10.10.1.2")
        runs = _hold(ONE, 1)
        servers.tell_changes(admission.events)
        await passes.settled()
        assert round(await waiting.on(LOOK) or 0) == 15 and agents.told == {ONE: runs}

        agents.told.clear()
        monkeypatch.setattr(slots, "placed", lambda: 1 / 0)
        hear("sandboxes_changed")
        await passes.settled()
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

    _set(ONE, "silent_since = now() - interval '61 seconds'")
    await _look()
    await _look()

    (told,) = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert told.levelno == logging.ERROR and vars(told)["problem"] == "outside"
    assert told.getMessage().startswith(f"server {ONE} has given no usable answer for a minute")
    assert f"{NO_ANSWER} Look at the server in Google Cloud" in told.getMessage(), "it reads as two sentences"
    assert _row(ONE)["room"] == 7, "what it held is kept for when it is back"

    del agents.answers[ONE]
    await _look()
    assert _row(ONE)["ready"] and _row(ONE)["silent_since"] is None and _lost() == []


def _lost() -> list[str]:
    with db.connect(autocommit=True) as conn:
        return servers.lost(conn)


async def test_a_server_is_lost_only_after_its_looks_have_failed_for_a_minute_without_a_break(agents):
    _server(ONE)
    agents.answers[ONE] = NO_ANSWER
    await _look()
    _set(ONE, "answered_at = now() - interval '1 hour', silent_since = now() - interval '59 seconds'")
    await _look()
    assert _lost() == [], "whenever it last answered"
    _set(ONE, "silent_since = now() - interval '61 seconds'")
    await _look()
    assert _lost() == [ONE]

    # A minute in which the scheduler asked nobody says nothing of the server.
    _set(ONE, "silent_since = now() - interval '9 minutes', silent_at = now() - interval '61 seconds'")
    await _look()
    assert _lost() == []

    agents.answers[ONE] = {"ready": False, "why": "its disk is almost full"}
    _set(ONE, LOST)
    await _look()
    assert _lost() == [], "it answers, so its runs go on there"


async def test_a_server_that_a_deploy_removes_is_not_told_once_it_holds_no_run(agents, caplog):
    """The deploy deletes it, so of course it stops answering. One that stops while it still holds a run is told."""
    for name in (ONE, TWO):
        _server(name)
        agents.answers[name] = NO_ANSWER
    _hold(TWO, 1)
    with db.connect(autocommit=True) as conn:
        servers.keep_only(conn, ())
    await _look()
    for name in (ONE, TWO):
        _set(name, "silent_since = now() - interval '61 seconds'")
    await _look()
    assert sorted(_lost()) == [ONE, TWO]
    told = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(told) == 1 and told[0].startswith(f"server {TWO} has given no usable answer for a minute")


async def test_a_server_that_never_answered_is_not_told(agents, caplog):
    servers.add(ONE, "10.10.1.2")
    agents.answers[ONE] = NO_ANSWER
    await _look()
    _set(ONE, "silent_since = now() - interval '61 seconds'")
    await _look()
    assert not caplog.records, "it may still be starting"


@pytest.mark.parametrize("lacks", ("ready", "why", "room", "machine_type", "commit", "disk_free_bytes", "disk_bytes"))
async def test_an_answer_that_lacks_something_is_a_look_that_failed(agents, caplog, lacks):
    _server(ONE)
    del agents.found[lacks]
    await _look()
    assert (_row(ONE)["ready"], _row(ONE)["why"]) == (False, servers.NO_ANSWER) and _row(ONE)["silent_since"]
    _set(ONE, "silent_since = now() - interval '61 seconds'")
    await _look()
    [told] = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert f"its answer has no usable {lacks}." in told and _lost() == [ONE]


async def test_an_answer_that_is_no_record_at_all_is_a_look_that_failed(agents, monkeypatch):
    async def page(self: _Asked, runs: list[str]) -> str:
        return "<html>"

    _server(ONE)
    monkeypatch.setattr(_Asked, "look", page)
    await _look()
    assert (_row(ONE)["ready"], _row(ONE)["why"]) == (False, servers.NO_ANSWER)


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


async def test_a_server_keeps_the_reason_it_gave_through_a_look_that_fails(agents):
    """Its reason stays true for all Muxxy knows, so the page goes on saying it until the server answers or is lost."""
    _server(ONE)
    agents.answers[ONE] = {"ready": False, "why": "Docker does not answer"}
    await _look()
    agents.answers[ONE] = NO_ANSWER
    await _look()
    await _look()
    assert _row(ONE)["why"] == "Docker does not answer"
    with db.connect(autocommit=True) as conn:
        shown = servers.shown(conn)[1]
    assert (shown.state, shown.why) == ("not_ready", "Docker does not answer")
    _set(ONE, "silent_since = now() - interval '61 seconds'")
    await _look()
    assert _row(ONE)["why"] == servers.LOST
    del agents.answers[ONE]
    await _look()
    assert (_row(ONE)["ready"], _row(ONE)["why"]) == (True, "")


# Telling of a change.


def _changes() -> list[tuple[str, str, str | None]]:
    """What is told now, each by the schema it was registered with."""
    told = Events()
    servers.tell_changes(told)
    for kind, payload, _ in told.emitted:
        assert kind == "server_state_changed"
        jsonschema.validate(payload, by_key()[(kind, 1)].json_schema)
    return [(payload["server"], payload["state"], payload["from_state"]) for _, payload, _ in told.emitted]


def test_each_change_of_a_servers_state_is_told_once_from_new_to_gone():
    assert _changes() == [], "the main server is there from the start"
    servers.add(ONE, "10.10.1.2", "e2-highmem-8")
    assert _changes() == [(ONE, "starting", None)] and _changes() == []
    _server_answers = "answered_at = now(), room = 7, commit = 'abc123'"
    _set(ONE, f"ready = true, {_server_answers}")
    assert _changes() == [(ONE, "ready", "starting")]
    _set(ONE, "ready = false, why = 'its disk is almost full'")
    assert _changes() == [(ONE, "not_ready", "ready")]
    _set(ONE, LOST)
    assert _changes() == [(ONE, "not_answering", "not_ready")]
    _set(CONTROL, "ready = false, why = 'task sandboxes do not start on it'")
    assert _changes() == [(CONTROL, "not_ready", "ready")]
    servers.remove(ONE)
    assert _changes() == [(ONE, "removed", "not_answering")] and _changes() == []


def test_how_long_a_server_has_not_been_ready_is_counted_through_every_state_but_ready():
    """What replaces a server reads it (costs/fleet.py): a start, an update and a stop in a row are one time."""

    def since() -> Any:
        _changes()
        return _row(ONE)["unready_since"]

    servers.add(ONE, "10.10.1.2")
    first = since()
    assert first is not None
    _set(ONE, "ready = false, answered_at = now(), room = 7, commit = 'older'")
    assert since() == first, "updating"
    _set(ONE, "ready = true, commit = 'abc123'")
    assert since() is None
    _set(ONE, LOST)
    assert since() is not None

    # One that was to go since it stopped, and is ready again, needs no other in its place.
    _set(ONE, "emptying_at = now()")
    assert since() is not None
    _set(ONE, "ready = true, answered_at = now(), silent_since = NULL, silent_at = NULL")
    assert since() is None


async def test_the_scheduler_tells_the_changes_after_each_look_and_gives_runs_the_room_it_found(
    agents,
    repo,  # noqa: F811
    monkeypatch,
):
    """A queued task that waits for a place starts as the look finds one, with no other event."""
    tasks, events = Tasks(), Heard()
    admission, started = _admission(tasks, events=events, max_running=9)
    running = [tasks.add(repo) for _ in range(2)]
    await admission.pass_once()
    assert started == running, "the main server holds 2"
    waits = tasks.add(repo)
    servers.add(ONE, "10.10.1.2")
    async with serving(admission, monkeypatch) as waiting:
        await waiting.on(LOOK)
        await passes.settled()
        assert started == [*running, waits] and _on(waits) == ONE
    told = [payload for kind, payload, _ in events.emitted if kind == "server_state_changed"]
    assert told == [{"server": ONE, "state": "ready", "from_state": None}]
    assert [payload for kind, payload, _ in events.emitted if kind == "sandbox_slot_freed"] == [{"server": ONE}]


def test_the_added_servers_are_read_with_the_runs_each_holds():
    _server(ONE)
    _server(TWO, emptying_at="2027-01-01")
    _server("mh-server-3", removed_at="2027-01-01")
    _hold(TWO, 2)
    slots.release(_hold(ONE, 1)[0])
    with db.connect(autocommit=True) as conn:
        found = servers.added(conn)
        assert servers.names_used(conn) and set(servers.names_used(conn)) == {ONE, TWO, "mh-server-3"}
    assert [(s.name, s.state, s.emptying, s.runs) for s in found] == [
        (ONE, "ready", False, 0),
        (TWO, "finishing", True, 2),
    ]


# How many at once.


def test_the_room_of_the_added_servers_is_of_those_that_answer_and_of_all():
    assert servers.added_room() == (0, 0, 0), "the main server's is not in it"
    _server(ONE)
    _server(TWO, room=5, answered=61)
    _server("mh-server-3", room=3, emptying_at="2027-01-01")
    _server("mh-server-4", room=9, removed_at="2027-01-01")
    _server("mh-server-5", room=None, ready=False, answered=None)
    assert servers.added_room() == (7, 15, 4)


def test_a_deployment_with_no_key_for_other_servers_reads_none(monkeypatch):
    _server(ONE)
    monkeypatch.delenv("MH_SERVERS_KEY")
    monkeypatch.setattr(db, "session", lambda *a, **k: pytest.fail("the store was read"))
    assert servers.added_room() == (0, 0, 0)


# What a person is shown.


DISK = "why = 'its disk is almost full'"
FULL: LiteralString = ", disk_free_bytes = 1, disk_bytes = 100"
# A row after looks that failed, which are too few to lose the server: one just now, and each one for 55 seconds.
FAILED: LiteralString = f"ready = false, why = '{servers.NO_ANSWER}', silent_at = now(), silent_since = now()"
FAILING: LiteralString = f"{FAILED} - interval '55 seconds'"
# A row after a task sandbox that did not start.
NOT_STARTED: LiteralString = f"ready = false, why = '{servers.NOT_STARTED}: the container is already in use'"


@pytest.mark.parametrize(
    ("columns", "then", "state", "why"),
    [
        pytest.param({}, None, "ready", "", id="ready"),
        pytest.param({"ready": False}, DISK, "not_ready", "its disk is almost full", id="not ready"),
        pytest.param({"answered": 20}, FAILED, "ready", "", id="one look failed"),
        pytest.param({"answered": 75}, FAILING, "ready", "", id="its looks fail, not yet for a minute"),
        pytest.param({"answered": 20}, FAILED + FULL, "not_ready", "its disk is almost full",
                     id="one look failed, on a full disk"),
        pytest.param({}, NOT_STARTED, "ready", "", id="a task sandbox did not start on it"),
        pytest.param({}, NOT_STARTED + FULL, "not_ready", "its disk is almost full",
                     id="a task sandbox did not start on it, on a full disk"),
        pytest.param({"answered": 61}, None, "not_ready", servers.NOT_HEARD, id="no look was made for a minute"),
        pytest.param({"answered": 600}, FAILED, "not_ready", servers.NOT_HEARD,
                     id="the first look for ten minutes failed"),
        pytest.param({"answered": 130}, f"{NOT_STARTED}, silent_since = now() - interval '110 seconds', "
                     "silent_at = now() - interval '61 seconds'", "not_ready", servers.NOT_HEARD,
                     id="a look failed, then none was made for a minute"),
        pytest.param({"commit": "older", "ready": False}, DISK, "updating", "", id="updating, whatever it lacks"),
        pytest.param({"answered": None, "commit": "", "ready": False}, None, "starting", "", id="it never answered"),
        pytest.param({"commit": "older", "emptying_at": "2027-01-01"}, None, "finishing", "",
                     id="being removed, on another commit"),
        pytest.param({"answered": None, "emptying_at": "2027-01-01"}, None, "finishing", "",
                     id="being removed before it ever answered"),
        pytest.param({"commit": "older", "emptying_at": "2027-01-01"}, LOST, "not_answering", "",
                     id="lost, whatever else it is"),
    ],
)  # fmt: skip
def test_a_server_is_shown_in_the_first_state_that_holds(columns, then, state, why):
    _server(ONE, **columns)
    if then:
        _set(ONE, then)
    with db.connect(autocommit=True) as conn:
        main, one = servers.shown(conn)
    assert (main.name, main.state) == ("Main server", "ready")
    assert (one.key, one.name, one.state, one.why) == (ONE, "Server 1", state, why)


def test_a_server_whose_looks_fail_before_it_ever_answered_is_still_starting():
    _server(ONE, answered=None, ready=False)
    _set(ONE, LOST)
    _set(ONE, "answered_at = NULL")
    with db.connect(autocommit=True) as conn:
        assert servers.lost(conn) == [ONE], "no run stays on it"
        assert [server.state for server in servers.shown(conn)] == ["ready", "starting"]


@pytest.mark.parametrize("main", [COMMIT, ""], ids=["the main server's commit known", "not known, as on a laptop"])
def test_a_person_is_told_ready_exactly_when_a_new_run_may_start_there(main):
    """The two cases that differ on purpose are in the table above: one failed look, and a failed start."""
    _server(CONTROL, room=2, address=None, commit=main)
    told_ready = 0
    for ready, commit, answered, emptying, removed in itertools.product(
        (True, False), (COMMIT, "older", ""), (0, 61, None), (None, "2027-01-01"), (None, "2027-01-01")
    ):
        _server(ONE, answered, ready=ready, commit=commit, emptying_at=emptying, removed_at=removed)
        with db.connect(autocommit=True) as conn:
            state = {server.key: server.state for server in servers.shown(conn, [ONE])}[ONE]
        gets_one = servers.places({}, 9).best(CONTROL) == ONE
        assert (state == "ready") == gets_one, (state, ready, commit, answered, emptying, removed)
        told_ready += gets_one
    assert told_ready == (1 if main else 0)


def test_an_added_server_says_that_the_main_servers_version_is_not_known():
    _set(CONTROL, "commit = ''")
    _server(ONE)
    with db.connect(autocommit=True) as conn:
        main, one = servers.shown(conn)
    assert (main.state, one.state, one.why) == ("ready", "not_ready", servers.NO_VERSION)


def test_the_main_server_stays_ready_while_the_scheduler_makes_no_look():
    """As in a restart: what asks runs on it, so its places are given whenever its row was filled last."""
    _set(CONTROL, "answered_at = now() - interval '10 minutes'")
    with db.connect(autocommit=True) as conn:
        assert [(server.state, server.why) for server in servers.shown(conn)] == [("ready", "")]
    assert servers.places({}, 9).best() == CONTROL


def test_a_server_that_is_gone_is_shown_while_a_run_holds_a_place_on_it():
    _server(ONE, removed_at="2027-01-01", emptying_at="2027-01-01")
    _server(TWO, removed_at="2027-01-01", answered=None)
    with db.connect(autocommit=True) as conn:
        assert [server.key for server in servers.shown(conn)] == [CONTROL]
        found = servers.shown(conn, [CONTROL, "mh-server-3", TWO, ONE])
    assert [(server.key, server.name, server.state, server.why) for server in found] == [
        (CONTROL, "Main server", "ready", ""),
        (ONE, "Server 1", "not_answering", ""),
        (TWO, "Server 2", "not_answering", ""),
        ("mh-server-3", "Server 3", "not_answering", ""),
    ], "the last has no row at all"
    assert (found[1].room, found[3].room) == (7, None)


def test_the_servers_are_shown_the_main_one_first_then_by_number_without_the_removed():
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM scheduler.server")
        assert servers.shown(conn) == [servers.Shown(CONTROL, "Main server", "", 2, "ready", "")], (
            "before its first look it is what a pass takes it for"
        )
    _server("mh-server-10")
    _server(TWO, room=None)
    _server(ONE, removed_at="2027-01-01")
    _server(CONTROL, room=2, address=None, ready=False)
    _set(
        CONTROL, "why = 'task sandboxes do not start on it', machine_type = 'e2-highmem-16', answered_at = '2026-01-01'"
    )
    with db.connect(autocommit=True) as conn:
        assert servers.shown(conn) == [
            servers.Shown(CONTROL, "Main server", "e2-highmem-16", 2, "not_ready", "task sandboxes do not start on it"),
            servers.Shown(TWO, "Server 2", "", None, "ready", ""),
            servers.Shown("mh-server-10", "Server 10", "", 7, "ready", ""),
        ]


def test_a_failed_look_and_a_failed_start_keep_new_runs_off_a_server_and_are_not_shown():
    """Through the functions that write them, and until the server is lost."""
    _server(ONE)
    with db.connect(autocommit=True) as conn:
        servers.start_failed(conn, ONE, "the container mh-sandbox-t-1-run-1 is already in use")
        for _ in range(2):
            assert [(server.state, server.why) for server in servers.shown(conn)] == [("ready", ""), ("ready", "")]
            assert servers.places({}, 9).best(CONTROL) is None
            servers._silent(ONE, "no answer in time")
        _set(ONE, "silent_since = now() - interval '61 seconds'")
        servers._silent(ONE, "no answer in time")
        assert servers.shown(conn)[1].state == "not_answering"
