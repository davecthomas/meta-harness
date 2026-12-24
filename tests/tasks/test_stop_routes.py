"""What the Task API keeps on a task's stop (stop_steps/stops.py): what ended it and where its pull request stands, sent
with its status, and what is noted on it later by `pressed`, `splitting`, `stops/fixed` and `waits_on`. Each note sends
`task_stop_changed` once it is saved, and a refused one sends nothing."""

import threading
import uuid
from collections.abc import Callable
from typing import Any

import pytest

from meta_harness import db, owners, remote, work
from meta_harness.stop_steps import stops
from meta_harness.stop_steps.stops import Stop
from meta_harness.tasks.client import TaskApiError, TaskClient

from .test_read_only_tasks import _for
from .test_task_service import CALLER_KEY, SERVICE_KEY, _as, _task, api, events, migrated  # noqa: F401
import goal_rows
from read_only import person

pytestmark = pytest.mark.db

PR = "https://github.com/davecthomas/meta-harness/pull/7"


@pytest.fixture(autouse=True)
def nobody_asking():
    yield
    work.Work.from_request(None).begin()


def _of(owner: str, api: Any, status: str = "failed", **said: Any) -> str:  # noqa: F811
    """A task of a goal this person owns, moved to this status."""
    with db.connect(autocommit=True) as conn:
        goal_id = goal_rows.insert(conn, owner, label=None)
    made = api.post("/v1/tasks", json=_task(goal_id=goal_id), headers=_as(SERVICE_KEY))
    assert made.status_code == 201, made.text
    task_id = made.json()["id"]
    _move(api, task_id, "running")
    if status != "running":
        _move(api, task_id, status, **{"reason": "the sandbox broke", "reason_kind": "sandbox_broke", **said})
    return task_id


def _move(api: Any, task_id: str, status: str, **said: Any) -> dict[str, Any]:  # noqa: F811
    moved = api.post(f"/v1/tasks/{task_id}/status", json={"status": status, **said}, headers=_as(SERVICE_KEY))
    assert moved.status_code == 200, moved.text
    return moved.json()


def _retry(api: Any, task_id: str) -> None:  # noqa: F811
    """Muxxy's own retry of the task."""
    body = {"action": "retry", "why": "it is fixed", "spent_usd": "0"}
    sent = api.post(f"/v1/tasks/{task_id}/drive", json=body, headers=_as(SERVICE_KEY))
    assert sent.status_code == 202, sent.text


def _stops(task_id: str) -> list[Stop]:
    with db.connect() as conn:
        return stops.saved(conn, [task_id]).get(task_id, [])


def _noted(events: Any, task_id: str) -> list[dict[str, str]]:  # noqa: F811
    return [p for what, p, f in events.events if what == "task_stop_changed" and f.get("task_id") == task_id]


# What is sent with a status, or with a cancel.


def test_a_status_says_what_ended_the_task_and_where_its_pull_request_stands(api):  # noqa: F811
    task_id = _of(person("user"), api, "running")
    _move(api, task_id, "running", pr_url=PR, head_sha="opened")
    parked = _move(api, task_id, "review_unresolved", reason="no", pull_head="head", work_sha="work")
    _move(api, task_id, "canceled", reason="it was closed", ended_by="pull_request")
    assert [(s.status, s.head_sha, s.work_sha, s.ended_by) for s in _stops(task_id)] == [
        ("review_unresolved", "head", "work", None),
        ("canceled", "head", "work", "pull_request"),
    ]
    assert parked["head_sha"] == "opened" and "words" not in parked and "cancel_by" not in parked, (
        "the answer is as before"
    )


def test_a_cancel_names_the_person_who_asked_and_otherwise_what_the_service_says(api):  # noqa: F811
    owner = person("user")
    # As one of Muxxy's services calls another for the person who asked it (owners.for_headers).
    for_them = {**_as(SERVICE_KEY), owners.FOR_USER: owner}
    sent: dict[str, tuple[dict[str, str], dict[str, str]]] = {
        "the console": (_for(owner, "user"), {"ended_by": "muxxy"}),
        "removing its issue": (for_them, {"ended_by": "person"}),
        "canceling its goal": (for_them, {"goal_ended": "canceled"}),
        "a closed issue": (_as(SERVICE_KEY), {"ended_by": "issue_closed"}),
        "a service that does not say": (_as(SERVICE_KEY), {}),
    }
    found = {}
    for name, (headers, body) in sent.items():
        task_id = _of(owner, api)
        assert api.post(f"/v1/tasks/{task_id}/cancel", json=body, headers=headers).status_code == 200
        found[name] = (_stops(task_id)[-1].ended_by, _stops(task_id)[-1].ended_who)
    assert found == {
        "the console": ("person", owner),
        "removing its issue": ("person", owner),
        "canceling its goal": ("goal", owner),
        "a closed issue": ("issue_closed", None),
        "a service that does not say": ("muxxy", None),
    }
    own = api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()["id"]
    api.post(f"/v1/tasks/{own}/cancel", json={"ended_by": "muxxy"}, headers=_as(CALLER_KEY))
    assert [(s.ended_by, s.ended_who) for s in _stops(own)] == [("person", "ops")], "a person's own key is the person"


def test_a_task_cleared_from_the_list_was_canceled_by_the_person_who_cleared_it(api):  # noqa: F811
    owner = person("user")
    task_id = _of(owner, api, "running")
    _move(api, task_id, "ready", pr_url=PR)
    assert api.post(f"/v1/tasks/{task_id}/clear", headers=_for(owner, "user")).status_code == 200
    assert [(s.ended_by, s.ended_who) for s in _stops(task_id)] == [("person", owner)]


def _pushed(api: Any, owner: str, head: str = "h2", work_sha: str = "w2") -> str:  # noqa: F811
    """A task parked with failing checks at work w1, whose person then pushed work that the sweep saw pass."""
    task_id = _of(owner, api, "running")
    _move(api, task_id, "running", pr_url=PR, head_sha="w0")
    failing = {"reason": "a check fails", "reason_kind": "checks_still_fail"}
    _move(api, task_id, "review_unresolved", **failing, pull_head="w1", work_sha="w1")
    body = {"pr_url": PR, "pull_head": head, "work_sha": work_sha}
    assert api.post(f"/v1/tasks/{task_id}/pull_stands", json=body, headers=_as(SERVICE_KEY)).json() == {"kept": True}
    return task_id


@pytest.mark.parametrize("ends", ("cancel", "clear"))
@pytest.mark.parametrize(("work_sha", "past"), (("w2", True), ("w1", False)), ids=("new work", "its base came in"))
def test_a_parked_task_ends_at_the_work_the_sweep_saw(api, ends, work_sha, past):  # noqa: F811
    owner = person("user")
    task_id = _pushed(api, owner, work_sha=work_sha)
    ended = api.post(f"/v1/tasks/{task_id}/{ends}", json={}, headers=_for(owner, "user"))
    assert ended.status_code == 200, ended.text

    failed, canceled = _stops(task_id)
    assert (failed.head_sha, failed.work_sha) == ("w1", "w1"), "the stop it was in keeps the work it stopped at"
    assert (canceled.head_sha, canceled.work_sha) == ("h2", work_sha)
    passed = stops.Told("pull_request_checks", canceled.at, {"head_sha": "h2", "state": "passed"})
    assert stops.standing([failed, canceled], (), [passed]) is (None if past else failed)


def test_where_a_pull_request_stands_is_kept_only_for_the_one_a_parked_task_waits_at(api):  # noqa: F811
    owner = person("user")
    task_id = _pushed(api, owner)

    def kept(pr_url: str, head: str) -> bool:
        body = {"pr_url": pr_url, "pull_head": head, "work_sha": head}
        return api.post(f"/v1/tasks/{task_id}/pull_stands", json=body, headers=_as(SERVICE_KEY)).json()["kept"]

    assert not kept(PR + "1", "h3"), "another pull request is not this one"
    again = {"action": "review", "why": "its checks run again", "spent_usd": "0"}
    assert api.post(f"/v1/tasks/{task_id}/drive", json=again, headers=_as(SERVICE_KEY)).status_code == 202
    assert not kept(PR, "h3"), "its workflow says where it stands from now on"
    body = {"pr_url": PR, "pull_head": "h3", "work_sha": "h3"}
    assert api.post("/v1/tasks/t-none/pull_stands", json=body, headers=_as(SERVICE_KEY)).status_code == 404


def test_a_task_parked_before_the_table_keeps_the_work_it_stopped_at(api):  # noqa: F811
    owner = person("user")
    task_id = _of(owner, api, "running")
    _move(api, task_id, "running", pr_url=PR, head_sha="w1")
    _move(api, task_id, "review_unresolved", reason_kind="checks_still_fail")
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM tasks.stop WHERE task_id = %s", (task_id,))
    body = {"pr_url": PR, "pull_head": "h2", "work_sha": "w2"}
    api.post(f"/v1/tasks/{task_id}/pull_stands", json=body, headers=_as(SERVICE_KEY))
    assert [(s.head_sha, s.work_sha) for s in _stops(task_id)] == [("w1", "w1")]


def test_an_unknown_ending_is_refused(api):  # noqa: F811
    task_id = _of(person("user"), api)
    assert (
        api.post(f"/v1/tasks/{task_id}/cancel", json={"ended_by": "rain"}, headers=_as(SERVICE_KEY)).status_code == 422
    )
    assert [s.status for s in _stops(task_id)] == ["failed"]


# pressed


def test_a_step_a_person_pressed_is_noted_on_the_stop_the_task_is_in(api, events):  # noqa: F811
    owner = person("user")
    task_id = _of(owner, api)
    pressed = api.post(f"/v1/tasks/{task_id}/pressed", json={"step": "edit_issue"}, headers=_for(owner, "user"))
    [stop] = _stops(task_id)
    assert (pressed.status_code, pressed.json()) == (200, {"stop": str(stop.id), "step": "edit_issue"})
    assert stop.pressed_step == "edit_issue" and stop.pressed_at is not None and stop.answered_at is None
    assert _noted(events, task_id) == [{"stop": str(stop.id), "what": "pressed"}]


@pytest.mark.parametrize(
    ("status", "step", "code"),
    [("running", "edit_issue", 409), ("ready", "edit_issue", 409), ("failed", "run_again", 422), ("failed", "", 422)],
)
def test_a_press_that_notes_nothing_is_refused_and_told_to_nobody(api, events, status, step, code):  # noqa: F811
    owner = person("user")
    task_id = _of(owner, api, status)
    refused = api.post(f"/v1/tasks/{task_id}/pressed", json={"step": step}, headers=_for(owner, "user"))
    assert refused.status_code == code, refused.text
    assert _noted(events, task_id) == [] and all(stop.pressed_step is None for stop in _stops(task_id))


def test_only_a_person_who_may_change_the_task_presses_a_step_of_it(api, events):  # noqa: F811
    task_id = _of(person("user"), api)
    body = {"step": "edit_issue"}
    assert api.post(f"/v1/tasks/{task_id}/pressed", json=body, headers=_as(SERVICE_KEY)).status_code == 403
    other = api.post(f"/v1/tasks/{task_id}/pressed", json=body, headers=_for(person("user"), "user"))
    assert other.status_code == 404, "another person's task is none of theirs"
    assert _noted(events, task_id) == [] and _stops(task_id)[0].pressed_step is None


# splitting


def _split(api: Any, task_id: str, action: str, splitting_id: str | None = None) -> Any:  # noqa: F811
    body = {"action": action, **({"splitting_id": splitting_id} if splitting_id else {})}
    return api.post(f"/v1/tasks/{task_id}/splitting", json=body, headers=_as(SERVICE_KEY))


def test_a_split_is_under_way_from_its_start_until_an_end_that_names_it(api, events):  # noqa: F811
    task_id = _of(person("user"), api)
    first = _split(api, task_id, "start").json()
    [stop] = _stops(task_id)
    assert (stop.splitting_id, str(stop.id)) == (first["splitting_id"], first["stop"]) and stop.splitting_at is not None

    # However long ago it began, a second start waits for its end: its parts may exist though its answer was lost.
    assert _split(api, task_id, "start").status_code == 409
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE tasks.stop SET splitting_at = now() - interval '16 minutes' WHERE id = %s", (stop.id,))
    assert _split(api, task_id, "start").status_code == 409 and _stops(task_id)[0].splitting_id == first["splitting_id"]

    assert _split(api, task_id, "end", first["splitting_id"]).status_code == 200
    assert (_stops(task_id)[0].splitting_at, _stops(task_id)[0].splitting_id) == (None, None)
    second = _split(api, task_id, "start").json()
    assert second["splitting_id"] != first["splitting_id"]

    # The first one's late end changes nothing, and neither does one of a split that has ended.
    assert _split(api, task_id, "end", first["splitting_id"]).status_code == 409
    assert _stops(task_id)[0].splitting_id == second["splitting_id"]
    assert _split(api, task_id, "end", second["splitting_id"]).status_code == 200
    assert _split(api, task_id, "end", second["splitting_id"]).status_code == 409

    told = [note["what"] for note in _noted(events, task_id)]
    assert told == ["splitting", "split_ended", "splitting", "split_ended"], "one for each change, none for a refusal"


def test_a_cancel_during_a_split_ends_no_split(api):  # noqa: F811
    task_id = _of(person("user"), api)
    first = _split(api, task_id, "start").json()
    api.post(f"/v1/tasks/{task_id}/cancel", headers=_as(SERVICE_KEY))
    assert _split(api, task_id, "start").status_code == 409, "it is under way on the stop before the cancel"
    ended = _split(api, task_id, "end", first["splitting_id"])
    assert ended.json()["stop"] == first["stop"] and _split(api, task_id, "start").status_code == 200


def test_a_split_that_cannot_be_one_is_refused(api, events):  # noqa: F811
    task_id = _of(person("user"), api)
    assert _split(api, task_id, "end").status_code == 422, "an end names its split"
    assert _split(api, task_id, "begin").status_code == 422
    assert _split(api, _of(person("user"), api, "running"), "start").status_code == 409
    assert _split(api, "t-none", "start").status_code == 404
    assert _noted(events, task_id) == []


def test_someone_who_may_only_read_the_task_splits_nothing(api, events):  # noqa: F811
    # The planner calls for the person who asked it, who sees a system goal's task and changes none.
    with db.connect(autocommit=True) as conn:
        goal_id = goal_rows.insert(conn, owners.SYSTEM, label=None, audience=owners.SYSADMIN)
    task_id = api.post("/v1/tasks", json=_task(goal_id=goal_id), headers=_as(SERVICE_KEY)).json()["id"]
    _move(api, task_id, "running")
    _move(api, task_id, "failed", reason="the sandbox broke")
    for_a_reader = {**_as(SERVICE_KEY), owners.FOR_USER: person("muxxy_dev"), owners.FOR_ROLE: "muxxy_dev"}
    assert api.get(f"/v1/tasks/{task_id}", headers=for_a_reader).json()["access"] == "read"

    def sends(**body: str) -> int:
        return api.post(f"/v1/tasks/{task_id}/splitting", json=body, headers=for_a_reader).status_code

    assert sends(action="start") == 403 and _stops(task_id)[0].splitting_id is None
    started = _split(api, task_id, "start").json()["splitting_id"]
    assert sends(action="end", splitting_id=started) == 403 and _stops(task_id)[0].splitting_id == started
    assert [note["what"] for note in _noted(events, task_id)] == ["splitting"]


def _both(send: Callable[[], Any]) -> list[Any]:
    """Sends the same request twice at once."""
    ready, found = threading.Barrier(2), []

    def one() -> None:
        ready.wait(10)
        found.append(send())

    threads = [threading.Thread(target=one) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    return found


@pytest.mark.overlapping
def test_one_of_two_splits_started_at_once_wins(api, events):  # noqa: F811
    task_id = _of(person("user"), api)
    answers = _both(lambda: _split(api, task_id, "start"))
    assert sorted(answer.status_code for answer in answers) == [200, 409]
    [won] = [answer.json()["splitting_id"] for answer in answers if answer.status_code == 200]
    assert _stops(task_id)[0].splitting_id == won
    assert [note["what"] for note in _noted(events, task_id)] == ["splitting"]


# stops/fixed


def _broken(api: Any, owner: str, line: str) -> str:  # noqa: F811
    return _of(owner, api, reason=line)


def _unique() -> str:
    """A word that no other test's error has: ids and numbers are left out of what names an error."""
    return uuid.uuid4().hex.translate(str.maketrans("0123456789", "ghijklmnop"))


def test_a_sysadmin_says_an_error_is_fixed_for_every_task_it_stopped_whoever_owns_it(api, events):  # noqa: F811
    named = _unique()
    mine, theirs = [_broken(api, person("user"), f"run 1 at /work/{n} met {named}") for n in ("a1", "b2")]
    another = _broken(api, person("user"), "something else broke")
    started = _broken(api, person("user"), f"run 1 at /work/c3 met {named}")
    _retry(api, started)
    key = _stops(mine)[0].error_key
    assert key == _stops(theirs)[0].error_key == _stops(started)[0].error_key != _stops(another)[0].error_key

    admin = _for(person("admin"), "admin")
    fixed = api.post("/v1/stops/fixed", json={"error_key": key}, headers=admin)
    assert (fixed.status_code, fixed.json()) == (200, {"tasks": sorted([mine, theirs])}), fixed.text
    assert all(_stops(task_id)[0].fixed_at is not None for task_id in (mine, theirs))
    assert _stops(another)[0].fixed_at is None and _stops(started)[0].fixed_at is None, "it goes on already"
    for task_id in (mine, theirs):
        assert _noted(events, task_id) == [{"stop": str(_stops(task_id)[0].id), "what": "fixed"}]

    again = api.post("/v1/stops/fixed", json={"error_key": key}, headers=admin)
    assert again.json() == {"tasks": []} and len(_noted(events, mine)) == 1, "said once"


def _fixed(api: Any, key: str | None) -> list[str]:  # noqa: F811
    said = api.post("/v1/stops/fixed", json={"error_key": key}, headers=_for(person("admin"), "admin"))
    assert said.status_code == 200, said.text
    return said.json()["tasks"]


def test_a_fix_is_marked_on_the_stop_that_stands_though_a_retry_answered_it(api, events):  # noqa: F811
    task_id = _broken(api, person("user"), f"it met {_unique()}")
    [failed] = _stops(task_id)
    # Retried, and canceled before its next run took a turn: the first failure is still what is in the way.
    _retry(api, task_id)
    _move(api, task_id, "canceled", reason="stop")
    assert _stops(task_id)[0].answered_at is not None

    assert _fixed(api, failed.error_key) == [task_id]
    assert [stop.fixed_at is not None for stop in _stops(task_id)] == [True, False]
    assert _noted(events, task_id) == [{"stop": str(failed.id), "what": "fixed"}]


def test_a_fix_is_not_marked_on_a_stop_that_the_task_got_past(api, events):  # noqa: F811
    named = f"it met {_unique()}"
    task_id = _broken(api, person("user"), named)
    key = _stops(task_id)[0].error_key
    _retry(api, task_id)
    _move(api, task_id, "running")
    _move(api, task_id, "failed", reason="its turns ran out", reason_kind="max_turns")
    assert _fixed(api, key) == [] and all(stop.fixed_at is None for stop in _stops(task_id))
    assert _noted(events, task_id) == []


def test_a_fix_gives_a_task_that_stopped_before_the_table_its_row(api, events):  # noqa: F811
    named = f"it met {_unique()}"
    owner = person("user")
    failed, canceled, pressed, another = (_broken(api, owner, line) for line in (*[named] * 3, "something else"))
    key = _stops(failed)[0].error_key
    for task_id in (canceled, pressed):
        _move(api, task_id, "canceled", reason="stop")
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM tasks.stop WHERE task_id = ANY(%s)", ([failed, canceled, pressed, another],))
    # Its press gave its cancel a row, and its failure none.
    sent = api.post(f"/v1/tasks/{pressed}/pressed", json={"step": "edit_issue"}, headers=_for(owner, "user"))
    assert sent.status_code == 200 and [stop.status for stop in _stops(pressed)] == ["canceled"]

    # Of a canceled one, only its events say that it had failed.
    assert _fixed(api, key) == sorted([failed, canceled, pressed])
    assert [(stop.status, stop.fixed_at is not None) for stop in _stops(failed)] == [("failed", True)]
    for task_id in (canceled, pressed):
        assert [(stop.status, stop.fixed_at is not None) for stop in _stops(task_id)] == [
            ("failed", True),
            ("canceled", False),
        ]
    assert _stops(another) == [], "nothing is written for an error that is not this one"
    assert _fixed(api, key) == [], "said once"


@pytest.mark.overlapping
def test_two_admins_who_mark_one_fix_at_once_mark_it_once(api, events, monkeypatch):  # noqa: F811
    task_id = _broken(api, person("user"), f"it met {_unique()}")
    key = _stops(task_id)[0].error_key
    _move(api, task_id, "canceled", reason="stop")
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM tasks.stop WHERE task_id = %s", (task_id,))
    reads, both = stops.read, threading.Barrier(2)

    def together(*args: Any) -> Any:
        found = reads(*args)
        both.wait(10)
        return found

    monkeypatch.setattr(stops, "read", together)
    assert sorted(_both(lambda: _fixed(api, key))) == [[], [task_id]]
    assert [stop.status for stop in _stops(task_id)] == ["failed", "canceled"], "the failure has one row"
    assert [note["what"] for note in _noted(events, task_id)] == ["fixed"]


def test_a_fix_that_fails_midway_marks_nothing_and_the_next_one_marks_every_task(api, events, monkeypatch):  # noqa: F811
    named = f"it met {_unique()}"
    tasks = sorted(_broken(api, person("user"), named) for _ in range(2))
    key, settles = _stops(tasks[0])[0].error_key, stops.settle

    def fails(conn: Any, task_id: str) -> Any:
        if task_id == tasks[1]:
            raise RuntimeError("the database is gone")
        return settles(conn, task_id)

    monkeypatch.setattr(stops, "settle", fails)
    with pytest.raises(RuntimeError):
        _fixed(api, key)
    assert [_stops(task_id)[0].fixed_at for task_id in tasks] == [None, None]

    monkeypatch.setattr(stops, "settle", settles)
    assert _fixed(api, key) == tasks
    assert all([note["what"] for note in _noted(events, task_id)] == ["fixed"] for task_id in tasks)


def test_a_task_that_starts_as_the_fix_is_marked_is_left_out(api, events, monkeypatch):  # noqa: F811
    task_id = _broken(api, person("user"), f"it met {_unique()}")
    key, reads = _stops(task_id)[0].error_key, stops.read

    def then_starts(*args: Any) -> Any:
        found = reads(*args)
        if task_id in found and _stops(task_id)[-1].answered_at is None:
            _retry(api, task_id)
        return found

    monkeypatch.setattr(stops, "read", then_starts)
    assert _fixed(api, key) == [] and _stops(task_id)[0].fixed_at is None and _noted(events, task_id) == []


def test_only_a_sysadmin_says_an_error_is_fixed(api, events):  # noqa: F811
    owner = person("user")
    task_id = _broken(api, owner, "it broke")
    body = {"error_key": _stops(task_id)[0].error_key}
    for headers in (_for(owner, "user"), _for(person("muxxy_dev"), "muxxy_dev"), _as(SERVICE_KEY), _as(CALLER_KEY)):
        assert api.post("/v1/stops/fixed", json=body, headers=headers).status_code == 403
    assert _stops(task_id)[0].fixed_at is None and _noted(events, task_id) == []


# The client other services call these through


def test_the_task_client_calls_each_of_them(api, monkeypatch):  # noqa: F811
    def call(method: str, path: str, headers: dict[str, str] | None = None, **kwargs: Any) -> Any:
        answer = api.request(method, path, headers={**_as(SERVICE_KEY), **(headers or {})}, **kwargs)
        if answer.is_error:
            raise remote.Refused("tasks", path, answer.status_code, answer.text)
        return answer.json()

    client = TaskClient("http://tasks.test", SERVICE_KEY)
    monkeypatch.setattr(client.http, "call", call)
    owner, admin = person("user"), person("admin")
    task_id = _of(owner, api, reason=f"it met {_unique()}")

    with work.current().seen_by(owner).run():
        client.pressed(task_id, "edit_issue", owner)
    assert _stops(task_id)[0].pressed_step == "edit_issue"

    splitting_id = client.start_split(task_id)
    assert _stops(task_id)[0].splitting_id == splitting_id
    with pytest.raises(TaskApiError) as refused:
        client.end_split(task_id, "another")
    assert refused.value.status == 409
    client.end_split(task_id, splitting_id)
    assert _stops(task_id)[0].splitting_id is None

    with work.current().seen_by(admin, "admin").run():
        assert client.fixed(str(_stops(task_id)[0].error_key), admin) == [task_id]

    client.pull_stands(task_id, PR, "h2", "w2")
    client.cancel(task_id, "its issue was closed", ended_by="issue_closed")
    assert _stops(task_id)[-1].ended_by == "issue_closed"


# waits_on


def test_what_a_stopped_task_waits_for_is_told_when_it_changes(api, events):  # noqa: F811
    task_id = _of(person("user"), api)

    def waits(refs: list[str] | None) -> None:
        sent = api.post(f"/v1/tasks/{task_id}/waits_on", json={"refs": refs}, headers=_as(SERVICE_KEY))
        assert sent.status_code == 200, sent.text

    for refs in (["github:o/r#1"], ["github:o/r#1"], [], None):
        waits(refs)
    stop = str(_stops(task_id)[0].id)
    assert _noted(events, task_id) == [{"stop": stop, "what": "waits"}] * 3, "none for the one that changed nothing"
    _retry(api, task_id)
    waits(["github:o/r#2"])
    assert len(_noted(events, task_id)) == 3, "a task that is not stopped has no stop to tell of"
