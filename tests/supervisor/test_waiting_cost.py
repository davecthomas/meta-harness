"""What a turn reads to say what the stopped tasks wait on (stop_steps/waiting.py). Stopped tasks stay on the list, a
canceled one for good, so a read for each of them would cost every turn more each day."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from meta_harness import db
from meta_harness.planner import store as goal_store
from meta_harness.stop_steps import waiting
from meta_harness.supervisor.loop import Supervisor
from meta_harness.tasks import store

from .test_event_finds_stopped_task import LIMIT, PAT, SAM, World, _looked_for_its_change, _saved, world  # noqa: F401 - a fixture
from .test_loop import Workflows, clean, migrated  # noqa: F401 - fixtures

pytestmark = pytest.mark.db

# What each task stopped on, with its facts and whether it has a pull request.
KINDS: list[tuple[str, dict[str, Any], int]] = [
    ("max_turns", {}, 0),
    ("NoModelKey", {}, 0),
    ("needs_work", {}, 0),
    ("DiskLimit", {}, 0),
    ("goal_budget_ended", {}, 0),
    ("nothing_changed", {}, 0),
    ("new_code", {}, 0),
    ("fix_rounds_used", {}, 21),
    ("conflict_unresolved", {"asked": "conflict"}, 22),
    ("check_limit_low", LIMIT, 23),
]


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each statement sent to the database since the list was last emptied."""
    sent: list[str] = []
    real = psycopg.Cursor.execute

    def execute(cursor: Any, query: Any, *args: Any, **kwargs: Any) -> Any:
        sent.append(str(query))
        return real(cursor, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, "execute", execute)
    return sent


def _one_more(made: World, like: str, kind: str, facts: dict[str, Any], pull: int) -> str:
    """Another task that stopped on this, in the same goal and repo. One that needs a change waits for an issue."""
    goal_id, repo, number = made.goals[like], made.repos[like], uuid.uuid4().int % 10**9
    ref, url = f"github:{repo}#{number}", f"https://github.com/{repo}/pull/{number}" if pull else ""
    task_id = made.tasks.stopped(kind, "boom", facts, pr_url=url, repo=repo, goal_id=goal_id, external_ref=ref)
    with db.connect(autocommit=True) as conn:
        goal_store.save_link(conn, ref, goal_id, repo, "open", [], task_id=task_id)
        if kind == "needs_work":
            _waits_for_an_open_issue(conn, made, task_id, like)
    return task_id


def _waits_for_an_open_issue(conn: psycopg.Connection, made: World, task_id: str, like: str) -> None:
    ref = f"github:{made.repos[like]}#{uuid.uuid4().int % 10**9}"
    goal_store.save_link(conn, ref, made.goals[like], made.repos[like], "open", [])
    store.set_waits_on(conn, task_id, [ref])


def test_twenty_more_stopped_tasks_take_no_more_reads(world: World, reads: list[str]):  # noqa: F811 - the fixture
    firsts = [world.stopped(PAT, kind, facts, pull, reason="boom") for kind, facts, pull in KINDS]
    with db.connect(autocommit=True) as conn:
        _waits_for_an_open_issue(conn, world, firsts[2], firsts[2])

    def looked() -> int:
        tasks = world.tasks.page(limit=1000)["tasks"]
        reads.clear()
        waiting.save(waiting.look(tasks, world.events), [task["id"] for task in tasks])
        return len(reads)

    # What a person's keys can run is kept from the first look.
    looked()
    few = looked()
    more = [_one_more(world, like, *kind) for like, kind in zip(firsts, KINDS, strict=True) for _ in range(2)]

    assert len(more) == 20 and looked() == few


async def test_nothing_more_is_read_of_a_task_whose_goal_or_issue_ended(
    world: World,  # noqa: F811 - the fixture
    monkeypatch: pytest.MonkeyPatch,
):
    """Its page is told once that it has no step left, and an event about what it stopped on reaches it no more."""
    canceled, met = world.stopped(PAT, "NoModelKey"), world.stopped(PAT, "NoModelKey")
    left, split = world.stopped(PAT, "NoModelKey"), world.stopped(PAT, "NoModelKey")
    going = world.stopped(PAT, "NoModelKey")
    await world.supervisor.pass_once()
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'canceled' WHERE id = %s", (world.goals[canceled],))
        conn.execute("UPDATE planner.goal SET status = 'met' WHERE id = %s", (world.goals[met],))
        conn.execute(
            "UPDATE planner.issue_link SET goal_id = %s WHERE ref = %s", (world.goals[going], world.refs[left])
        )
        conn.execute(
            "UPDATE planner.issue_link SET split_into = ARRAY['github:o/r#5'] WHERE ref = %s", (world.refs[split],)
        )
    asked: list[str] = []
    real = world.events.read

    def read(*args: Any, **filters: Any) -> dict[str, Any]:
        asked.append(str(filters.get("task_id")))
        return real(*args, **filters)

    monkeypatch.setattr(world.events, "read", read)
    looked = waiting.look(world.tasks.page()["tasks"], world.events)

    assert set(looked.ended) == {canceled, met, left, split} and set(looked.read) == {going}
    assert asked and set(asked) == {going}
    assert waiting.save(looked, world.goals) == {canceled, met, left, split}
    ended = _saved(canceled)
    assert (ended["condition"], ended["about"], ended["steps"]) == (None, None, {"own": "", "steps": []})
    assert await world.hears("user_key_set", actor=PAT, payload={"provider": "openai"}) == 1


def test_a_row_is_written_only_when_it_changed(world: World):  # noqa: F811 - the fixture
    first, second = world.two("NoModelKey")

    def saved() -> list[tuple[Any, ...]]:
        tasks = world.tasks.page()["tasks"]
        waiting.save(waiting.look(tasks, world.events), [first, second])
        with db.connect(autocommit=True) as conn:
            return conn.execute("SELECT task_id, xmin::text FROM supervisor.standing ORDER BY task_id").fetchall()

    with db.connect(autocommit=True) as conn:
        for task_id in (first, second):
            conn.execute(
                "INSERT INTO supervisor.standing (task_id, owner, situation, reason) VALUES (%s, 'operator', 's', 'r')",
                (task_id,),
            )
    before = dict(saved())
    assert _saved(second)["about"] == {"people": [SAM]} and dict(saved()) == before

    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'canceled' WHERE id = %s", (world.goals[first],))
    after = dict(saved())
    assert after[first] != before[first] and after[second] == before[second]


def _stopped_ago(task_id: str, hours: int) -> None:
    with db.connect(autocommit=True) as conn:
        for table, column, key in (("tasks.task", "status_changed_at", "id"), ("tasks.stop", "at", "task_id")):
            conn.execute(
                f"UPDATE {table} SET {column} = now() - make_interval(hours => %s) WHERE {key} = %s", (hours, task_id)
            )


def test_what_merged_in_a_repo_is_read_once_from_the_oldest_stop_that_only_a_merge_ends(
    world: World,  # noqa: F811 - the fixture
    monkeypatch: pytest.MonkeyPatch,
):
    """A task whose every issue closed goes on already, so no merge is read for it, however old its stop is."""
    like = world.stopped(PAT, "NoModelKey")
    closed, old, late = (_one_more(world, like, "needs_work", {}, 0) for _ in range(3))
    for task_id, hours in ((closed, 9), (old, 5), (late, 1)):
        _stopped_ago(task_id, hours)
        world.waits_on(task_id, [])
        _looked_for_its_change(world, task_id)
    with db.connect(autocommit=True) as conn:
        store.set_waits_on(conn, old, None)
        store.set_waits_on(conn, late, None)
    merged = world.tasks.stopped("max_turns", repo=world.repos[like], pr_url="https://github.com/o/r/pull/9")
    world.tasks.ids.remove(merged)
    at = datetime.now(UTC) - timedelta(hours=3)
    since: list[str] = []

    def read(from_position: int = 0, limit: int = 500, **filters: Any) -> dict[str, Any]:
        if filters.get("event_type") != "pull_request_merged":
            return {"events": []}
        since.append(filters["since"])
        event = {"task_id": merged, "source": "run", "time_utc": at.isoformat(), "payload": {"merge_sha": "c" * 40}}
        return {"events": [{**event, "event_type": "pull_request_merged", "position": 1}]}

    monkeypatch.setattr(world.events, "read", read)

    found = waiting.look(world.tasks.page()["tasks"], world.events).read

    assert {task_id: found[task_id].change.merged for task_id in (closed, old, late)} == {
        closed: False,
        old: True,
        late: False,
    }
    assert found[closed].change.closed
    assert [datetime.now(UTC) - datetime.fromisoformat(each) < timedelta(hours=6) for each in since] == [True]


@pytest.mark.parametrize("ended", ["canceled", "met"])
async def test_no_model_reads_why_a_task_failed_once_its_goal_ended(world: World, ended: str):  # noqa: F811
    asked: list[str] = []

    async def reads(reason: str) -> tuple[str, str, str, str]:
        asked.append(reason)
        return "permanent", "", "test-model", "0.01"

    world.supervisor = Supervisor(world.tasks, world.events, Workflows(), world.host, diagnoser=reads)
    over = world.stopped(PAT, "new_code", reason="over")
    world.stopped(PAT, "new_code", reason="going")
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = %s WHERE id = %s", (ended, world.goals[over]))

    await world.supervisor.pass_once()

    assert asked == ["going"]
    assert _saved(over)["situation"] == "failed_goal_ended"


async def test_tasks_that_only_wait_are_read_together(world: World, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    """The Task Manager does nothing for them, so nothing has to be saved before it does."""
    first, second = world.two("needs_work", {"run": 1, "change": "the new column"}, autonomy="full")
    real, looked = waiting.look, []

    def look(tasks: Any, *said: Any) -> waiting.Looked:
        looked.append(sorted(task["id"] for task in tasks))
        return real(tasks, *said)

    monkeypatch.setattr(waiting, "look", look)

    await world.supervisor.pass_once()

    assert {_saved(each)["situation"] for each in (first, second)} == {"waits_for_work"}
    assert looked == [sorted([first, second])]
