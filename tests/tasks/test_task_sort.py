# Created by Muxxy in run t-d2fb47b2f63e:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""GET /v1/tasks sorts the whole list before it takes a page (tasks/store.py SORTS, sorting.py)."""

import uuid
from datetime import datetime, timedelta, timezone

import goal_rows
import pytest

from meta_harness import db, remote, work
from meta_harness.tasks import store
from meta_harness.tasks.client import TaskClient, queue_order

from .test_task_service import SERVICE_KEY, _as, _task, api, events, migrated  # noqa: F401 - fixtures

pytestmark = pytest.mark.db

NOW = datetime.now(timezone.utc)


@pytest.fixture(autouse=True)
def nobody_asking():
    yield
    work.Work.from_request(None).begin()


def _goal(owner: str = "op@example.com") -> str:
    goal_id = "g-" + uuid.uuid4().hex[:12]
    with db.connect(autocommit=True) as conn:
        goal_rows.insert(conn, owner, goal_id=goal_id)
    return goal_id


def _made(api, goal_id: str, **columns) -> str:  # noqa: F811 - the fixture
    """A task of the goal, with these columns set as the database holds them."""
    made = api.post("/v1/tasks", json=_task(goal_id=goal_id), headers=_as(SERVICE_KEY))
    assert made.status_code in (200, 201), made.text
    task_id = made.json()["id"]
    if columns:
        sets = ", ".join(f"{name} = %s" for name in columns)
        with db.connect(autocommit=True) as conn:
            conn.execute(f"UPDATE tasks.task SET {sets} WHERE id = %s", [*columns.values(), task_id])
    return task_id


def _list(api, goal_id: str, query: str = "") -> dict:  # noqa: F811 - the fixture
    found = api.get(f"/v1/tasks?goal_id={goal_id}&limit=100{query}", headers=_as(SERVICE_KEY))
    assert found.status_code == 200, found.text
    return found.json()


def _ids(api, goal_id: str, query: str = "") -> list[str]:  # noqa: F811 - the fixture
    return [t["id"] for t in _list(api, goal_id, query)["tasks"]]


def _hold(task_id: str, kind: str) -> None:
    with db.connect(autocommit=True) as conn:
        conn.execute("INSERT INTO scheduler.task_hold (task_id, kind, reason) VALUES (%s, %s, 'why')", (task_id, kind))


def _ran(events, task_id: str, seconds: float, finished: bool = True) -> None:  # noqa: F811 - the fixture
    """Run events for the task: a run that took this long, ended or still going."""
    began = NOW - timedelta(seconds=seconds + 5)
    events.events.append(("run_prompt", {"run_id": "r1"}, {"task_id": task_id, "time_utc": began.isoformat()}))
    if finished:
        ended = (began + timedelta(seconds=seconds)).isoformat()
        events.events.append(("attempt_finished", {"run_id": "r1"}, {"task_id": task_id, "time_utc": ended}))


def _days(n: int) -> datetime:
    return NOW - timedelta(days=n)


def _setup(api, events, name: str) -> tuple[str, list[str]]:  # noqa: F811 - the fixtures
    """A goal with four tasks for the sort, and their ids in the order its ascending sort gives. The last has
    nothing to sort by, where a sort can lack a value."""
    goal = _goal()
    if name == "title":
        ids = [_made(api, goal, title=t) for t in ("Apple", "banana", "Cherry", "")]
    elif name == "repo":
        ids = [_made(api, goal, repo=r) for r in ("a/x", "b/x", "c/x", "")]
    elif name == "pull_request":
        ids = [_made(api, goal, pr_url=f"https://github.com/o/r/pull/{n}") for n in (2, 9, 10)]
        ids.append(_made(api, goal, pr_url=None))
    elif name == "last_updated":
        ids = [_made(api, goal, status_changed_at=_days(n)) for n in (3, 2, 1)]
        ids.append(_made(api, goal, status_changed_at=None))
    elif name == "status":
        ids = [
            _made(api, goal, status="queued"),
            _made(api, goal, status="running"),
            _made(api, goal, status="closed"),
            _made(api, goal, status="failed"),
        ]
    elif name == "why_waiting":
        ids = [
            _made(api, goal, status="blocked"),
            _made(api, goal, status="queued"),
            _made(api, goal, status="queued"),
            _made(api, goal, status="running"),
        ]
        _hold(ids[1], "goal_budget")
        _hold(ids[2], "goal_parallel")
    else:
        ids = [_made(api, goal) for _ in range(4)]
        _ran(events, ids[0], 50)
        _ran(events, ids[1], 100)
        _ran(events, ids[2], 1000, finished=False)
    return goal, ids


NAMES = ["title", "status", "why_waiting", "repo", "pull_request", "running_time", "last_updated"]


@pytest.mark.parametrize("name", NAMES)
def test_each_name_sorts_the_tasks_in_both_directions_with_a_blank_last(api, events, name):  # noqa: F811
    goal, ids = _setup(api, events, name)
    # Every task has a status, so a sort by it has no blank.
    blanks = [] if name == "status" else ids[-1:]
    wanted = ids[: len(ids) - len(blanks)]

    up = _ids(api, goal, f"&sort={name}")
    down = _ids(api, goal, f"&sort={name}&descending=true")

    assert up == ids
    assert down == list(reversed(wanted)) + blanks


def test_a_title_sorts_without_regard_to_case_and_a_tie_goes_to_the_newest_change_then_the_id(api, events):  # noqa: F811
    goal = _goal()
    old = _made(api, goal, title="same", status_changed_at=_days(2))
    new = _made(api, goal, title="SAME", status_changed_at=_days(1))
    first = _made(api, goal, title="alpha")

    assert _ids(api, goal, "&sort=title") == [first, new, old]
    assert _ids(api, goal, "&sort=title&descending=true") == [new, old, first]


def test_a_name_that_is_not_in_the_table_is_a_bad_query_value(api):  # noqa: F811
    refused = api.get("/v1/tasks?sort=color", headers=_as(SERVICE_KEY))
    assert refused.status_code == 422


def test_the_names_the_route_takes_are_the_sorts_the_store_can_do(api):  # noqa: F811
    parameters = api.get("/openapi.json").json()["paths"]["/v1/tasks"]["get"]["parameters"]
    [sort] = [p for p in parameters if p["name"] == "sort"]
    taken = {v for option in sort["schema"]["anyOf"] for v in option.get("enum", [])}

    assert taken == set(store.SORTS) | {store.RUN_TIME_SORT} == set(NAMES)


@pytest.mark.parametrize("name", ["title", "running_time"])
def test_two_pages_of_a_sorted_list_hold_each_task_once_and_the_second_goes_on_from_the_first(api, events, name):  # noqa: F811
    goal = _goal()
    # Every task has the same value, so only the tie order tells them apart.
    ids = [_made(api, goal, title="same", status_changed_at=_days(n)) for n in range(5)]
    for task_id in ids[:2]:
        _ran(events, task_id, 10)
    for descending in ("false", "true"):
        query = f"&sort={name}&descending={descending}"
        whole = _ids(api, goal, query)
        first = _ids(api, goal, f"{query}&limit=2")
        second = _ids(api, goal, f"{query}&limit=2&offset=2")
        third = _ids(api, goal, f"{query}&limit=2&offset=4")
        assert first + second + third == whole
        assert sorted(whole) == sorted(ids)


@pytest.mark.parametrize("name", NAMES)
def test_the_filters_and_the_total_answer_the_same_with_a_sort_as_without_one(api, events, name):  # noqa: F811
    goal = _goal()
    made = [_made(api, goal, status=s) for s in ("queued", "queued", "running", "closed")]
    _ran(events, made[0], 5)
    plain = api.get(f"/v1/tasks?goal_id={goal}&stage=queued&limit=1", headers=_as(SERVICE_KEY)).json()
    sorted_ = api.get(f"/v1/tasks?goal_id={goal}&stage=queued&limit=1&sort={name}", headers=_as(SERVICE_KEY)).json()

    assert sorted_["total"] == plain["total"] == 2
    assert {t["id"] for t in _list(api, goal, f"&stage=queued&sort={name}")["tasks"]} == set(made[:2])
    assert _list(api, goal, f"&status=closed&sort={name}")["tasks"][0]["id"] == made[3]


def test_with_no_sort_the_order_is_priority_then_oldest_first(api):  # noqa: F811
    goal = _goal()
    low_old = _made(api, goal, priority=0, created_at=_days(5))
    low_new = _made(api, goal, priority=0, created_at=_days(1))
    high = _made(api, goal, priority=9, created_at=_days(1))

    assert _ids(api, goal) == [high, low_old, low_new]
    assert _ids(api, goal, "&descending=true") == [high, low_old, low_new]


def test_a_sort_by_title_reads_run_events_for_the_pages_tasks_only(api, events, monkeypatch):  # noqa: F811
    goal = _goal()
    ids = [_made(api, goal, title=t) for t in ("a", "b", "c", "d")]
    read: list[str] = []
    real = events.read

    def reading(*args, **filters):
        read.append(filters.get("task_id", ""))
        return real(*args, **filters)

    monkeypatch.setattr(events, "read", reading)
    page = _ids(api, goal, "&sort=title&limit=2")

    assert page == ids[:2]
    assert {i for ids_read in read for i in ids_read.split(",")} == set(page)


def test_a_sort_by_running_time_counts_a_run_going_now_up_to_the_read(api, events):  # noqa: F811
    goal = _goal()
    finished = _made(api, goal)
    going = _made(api, goal)
    _ran(events, finished, 10)
    _ran(events, going, 500, finished=False)

    shown = _list(api, goal, "&sort=running_time&descending=true")["tasks"]

    assert [t["id"] for t in shown] == [going, finished]


def test_a_user_reads_only_their_own_goals_tasks_sorted_or_not(api, events):  # noqa: F811
    ana, bo = f"ana-{uuid.uuid4().hex[:6]}@example.com", f"bo-{uuid.uuid4().hex[:6]}@example.com"
    mine, theirs = _goal(ana), _goal(bo)
    own = [_made(api, mine, title=t) for t in ("b", "a")]
    other = _made(api, theirs, title="c")
    _ran(events, own[0], 5)
    _ran(events, other, 50)
    as_ana = {**_as(SERVICE_KEY), "X-MH-Actor": ana, "X-MH-Role": "user"}

    for query in ("", "?sort=title", "?sort=running_time&descending=true", "?sort=why_waiting"):
        found = api.get(f"/v1/tasks{query}{'&' if query else '?'}limit=100", headers=as_ana).json()
        assert {t["id"] for t in found["tasks"]} == set(own)
        assert found["total"] == 2
        assert other not in [t["id"] for t in found["tasks"]]


def test_two_users_who_sort_by_running_time_in_turn_each_get_their_own_tasks_in_order(api, events, monkeypatch):  # noqa: F811
    """The times are kept from one read to the next, and one user's hold none of another's tasks."""
    from meta_harness import kept

    monkeypatch.setattr(kept, "heard_recently", lambda: True)
    people = [f"{name}-{uuid.uuid4().hex[:6]}@example.com" for name in ("ana", "bo")]
    ran: dict[str, list[str]] = {}
    for person in people:
        goal = _goal(person)
        ran[person] = [_made(api, goal) for _ in range(2)]
        for task_id, seconds in zip(ran[person], (5, 50), strict=True):
            _ran(events, task_id, seconds)

    for person in people:
        headers = {**_as(SERVICE_KEY), "X-MH-Actor": person, "X-MH-Role": "user"}
        for descending, wanted in (("false", ran[person]), ("true", ran[person][::-1])):
            found = api.get(f"/v1/tasks?sort=running_time&descending={descending}", headers=headers).json()
            assert [t["id"] for t in found["tasks"]] == wanted, f"{person}, descending={descending}"


def test_two_running_time_reads_with_no_run_ending_read_the_events_once(api, events, monkeypatch):  # noqa: F811
    from meta_harness import kept

    goal = _goal()
    _ran(events, _made(api, goal), 10)
    monkeypatch.setattr(kept, "heard_recently", lambda: True)
    read: list[str] = []
    real = events.read

    def reading(*args, **filters):
        read.append(filters.get("task_id", ""))
        return real(*args, **filters)

    monkeypatch.setattr(events, "read", reading)
    _made(api, goal)
    # A page of one task reads its own events; the reading of every visible task names more than one.
    _list(api, goal, "&sort=running_time&limit=1")
    after_first = len([ids for ids in read if "," in ids])
    _list(api, goal, "&sort=running_time&limit=1")
    read = [ids for ids in read if "," in ids]

    assert after_first > 0
    assert len(read) == after_first


def test_tasks_read_in_parts_are_put_in_the_order_the_whole_list_has(api, events):  # noqa: F811 - the fixtures
    """The task client reads many tasks by their ids in parts, and queue_order puts them as the store lists them."""
    goal = _goal()
    same = _days(3).replace(microsecond=0)
    for priority, made in [(0, _days(1)), (2, _days(1)), (0, same), (0, same), (1, _days(9)), (0, _days(5))]:
        _made(api, goal, priority=priority, created_at=made)
    listed = _list(api, goal)["tasks"]
    assert sorted(reversed(listed), key=queue_order) == listed and len(listed) == 6


def _client(api) -> TaskClient:  # noqa: F811 - the fixture
    """A control-plane service's client of this task service."""
    api.headers.update(_as(SERVICE_KEY))
    client = TaskClient("http://tasks.test", SERVICE_KEY)
    client.http = remote.SyncRemote("tasks", api)
    return client


def test_the_client_reads_a_persons_newest_tasks_by_when_their_status_last_changed(api):  # noqa: F811
    ana, bo = (f"{name}-{uuid.uuid4().hex[:6]}@example.com" for name in ("ana", "bo"))
    one, two = _goal(ana), _goal(ana)
    # The newest change is on the task made first, with the lowest priority, which ended.
    ended = _made(api, one, status="closed", priority=0, status_changed_at=_days(1))
    queued = _made(api, one, status="queued", priority=9, status_changed_at=_days(3))
    other = _made(api, two, status="queued", priority=5, status_changed_at=_days(2))
    _made(api, _goal(bo), status="closed", status_changed_at=_days(0))
    client = _client(api)

    def newest(limit: int = 10, **held: str) -> list[str]:
        return [task["id"] for task in client.newest(limit, **held)["tasks"]]

    with work.current().seen_by(ana).run():
        assert newest() == [ended, other, queued]
        assert newest(1) == [ended] and client.newest(1)["total"] == 3
        assert newest(goal_id=one) == [ended, queued]
        assert newest(stage="queued") == [other, queued]
        assert newest(goal_id=one, stage="queued") == [queued]


def test_the_newest_task_is_never_a_deploys_smoke_task(api):  # noqa: F811
    """A sysadmin reads the smoke tasks, which are of no goal: the Tasks page leaves them out, and so does this."""
    root = f"root-{uuid.uuid4().hex[:6]}@example.com"
    mine = _made(api, _goal(root), status_changed_at=_days(-1))
    smoke = api.post("/v1/tasks", json=_task(task_type="smoke"), headers=_as(SERVICE_KEY)).json()["id"]
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE tasks.task SET status_changed_at = %s WHERE id = %s", (_days(-2), smoke))
    client = _client(api)

    with work.current().seen_by(root, "admin").run():
        assert smoke in [task["id"] for task in client.list(limit=None)]
        assert [task["id"] for task in client.newest(1)["tasks"]] == [mine]
