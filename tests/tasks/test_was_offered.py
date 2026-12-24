"""What the Task API notes on a stop once something started the task again: whether the table of a stopped task's steps
offered that step (stop_steps/noted.py). The start is saved and answered first, and nothing about it changes."""

import logging
from decimal import Decimal
from typing import Any

import pytest

from meta_harness import db
from meta_harness.stop_steps import decide, facts, noted, steps, stops
from meta_harness.stop_steps.decide import Next, Offered
from meta_harness.stop_steps.stops import Stop
from meta_harness.tasks import store

from .test_read_only_tasks import _for
from .test_stop_routes import PR, _move, _of, _stops, nobody_asking  # noqa: F401
from .test_task_service import SERVICE_KEY, _as, _task, api, events, migrated  # noqa: F401
import goal_rows
from read_only import person

pytestmark = pytest.mark.db


@pytest.fixture
def offers(monkeypatch):
    """What the table offers in place of its own reading: the names of a person's steps, Muxxy's own step, and what
    could not be read."""

    def set_to(*names: str, own: str = "", unread: tuple[str, ...] = ()) -> None:
        found = Next(None, "", "nothing", "holds", "", own=own, steps=tuple(map(Offered, names)), unread=unread)
        monkeypatch.setattr(decide, "offered", lambda stop, facts: found)

    return set_to


def _last(task_id: str) -> Stop:
    return _stops(task_id)[-1]


def _parked(api: Any, owner: str) -> str:  # noqa: F811
    task_id = _of(owner, api, "running")
    _move(api, task_id, "running", pr_url=PR, head_sha="opened")
    _move(api, task_id, "review_unresolved", reason="no", reason_kind="fix_rounds_used", pull_head="h", work_sha="w")
    return task_id


def _set(task_id: str, column: str, value: Any) -> None:
    with db.connect(autocommit=True) as conn:
        conn.execute(f"UPDATE tasks.task SET {column} = %s WHERE id = %s", (value, task_id))


def _send(api: Any, task_id: str, request: str, headers: dict[str, str], **body: Any) -> None:  # noqa: F811
    sent = api.post(f"/v1/tasks/{task_id}/{request}", json=body, headers=headers)
    assert sent.status_code == 202, sent.text


def _drive(api: Any, task_id: str, action: str) -> None:  # noqa: F811
    _send(api, task_id, "drive", _as(SERVICE_KEY), why="it can move on", action=action)


@pytest.fixture
def told(events, monkeypatch):  # noqa: F811
    """The event service, which has the events the Task API sent it."""
    from meta_harness.run_service import routing

    monkeypatch.setattr(routing, "runs_on", lambda tier, email: False)
    monkeypatch.setattr(events, "read", lambda *_, **__: {"events": []}, raising=False)
    return events


def test_a_start_is_noted_by_what_was_offered_to_whoever_asked_for_it(api, told):  # noqa: F811
    owner = person("user")
    # A one-off that Muxxy is about to try again itself offers the person nothing yet.
    task_id = _of(owner, api)
    _send(api, task_id, "retry", _for(owner, "user"))
    assert (_last(task_id).answered_who, _last(task_id).was_offered) == (owner, False)
    task_id = _of(owner, api)
    _drive(api, task_id, "retry")
    assert (_last(task_id).answered_who, _last(task_id).was_offered) == (stops.MUXXY, True)
    # Muxxy has used its tries, so the person has theirs.
    task_id = _of(owner, api)
    _set(task_id, "drives", store.MAX_DRIVES)
    _send(api, task_id, "retry", _for(owner, "user"))
    assert (_last(task_id).answered_by, _last(task_id).was_offered) == (steps.RUN_AGAIN, True)
    # A task with no key would stop the same way.
    task_id = _of(owner, api, reason="no key", reason_kind="NoModelKey", reason_facts={})
    _send(api, task_id, "retry", _for(owner, "user"))
    assert _last(task_id).was_offered is False


def test_what_was_offered_is_worked_out_once_the_start_is_saved_from_the_task_as_it_was(
    api,  # noqa: F811
    told,
    monkeypatch,
):
    seen = []

    def spy(stop: Stop | None, found: facts.Facts) -> Next:
        with db.connect() as conn:
            seen.append((store.get(conn, task_id)["status"], stop, found))
        return Next(stop, "", "nothing", "holds", "", steps=(Offered(steps.START_OVER),))

    monkeypatch.setattr(decide, "offered", spy)
    owner = person("user")
    task_id = _parked(api, owner)
    _set(task_id, "max_usd", 20)
    # As the event service has it by the time it is read: a start over on record would put the stop behind the task.
    at = "2999-01-01T00:00:00+00:00"
    after = {"position": 1, "task_id": task_id, "event_type": "task_restarted", "time_utc": at, "payload": {}}
    monkeypatch.setattr(told, "read", lambda *_, **filters: {"events": [after] if not _[0] else []})
    _send(api, task_id, "restart", _for(owner, "user"), max_usd=40)
    [(status, stop, found)] = seen
    assert status == "queued", "the start was saved by then"
    assert stop is not None and stop.cause == "fix_rounds_used" and stop.answered_by is None
    assert (found.status, found.limit_usd, len(found.streak)) == ("review_unresolved", "20.00", 1)
    assert (_last(task_id).answered_by, _last(task_id).was_offered) == (steps.START_OVER, True)


def test_the_model_that_the_start_itself_was_sent_to_is_not_one_the_task_had_tried(api, told, monkeypatch):  # noqa: F811
    from meta_harness.run_service import routing

    monkeypatch.setattr(routing, "runs_on", lambda tier, email: True)
    owner = person("user")
    found = {}
    for when in ("2020-01-01T00:00:00+00:00", "2999-01-01T00:00:00+00:00"):
        task_id = _of(owner, api, reason="it ran out", reason_kind="max_turns")
        routes = (("standard", "2019-01-01T00:00:00+00:00"), ("complex", when))
        routed = {"task_id": task_id, "event_type": "task_routed"}
        page = {
            "events": [
                routed | {"position": position, "time_utc": at, "payload": {"tier": tier}}
                for position, (tier, at) in enumerate(routes, 1)
            ]
        }
        monkeypatch.setattr(told, "read", lambda after=0, *_, page=page, **__: {"events": []} if after else page)
        _send(api, task_id, "retry", _for(owner, "user"), complexity="high")
        found[when[:4]] = _last(task_id).was_offered
    assert found == {"2020": False, "2999": True}


def test_a_start_of_a_task_that_had_not_stopped_is_left_alone(api, told, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(noted, "_note", lambda _, start: asked.append(start.before["status"]))
    owner = person("user")
    task_id = _of(owner, api, "running")
    _move(api, task_id, "ready", pr_url=PR, head_sha="opened")
    _send(api, task_id, "retry", _for(owner, "user"))
    assert asked == []


def test_a_try_that_muxxy_took_is_offered_only_when_today_s_rules_left_it_one(api, told):  # noqa: F811
    """The Task Manager writes a try down right after its start, so the record may name it by the time this is asked."""
    from meta_harness.supervisor import ledger

    def noted(remedy: str, before: bool) -> bool | None:
        task_id = _parked(api, person("user"))
        with db.connect(autocommit=True) as conn:
            goal_id = store.get(conn, task_id)["goal_id"]
        record = {"situation": "s", "because": "b", "did": "d", "next": "n", "error": None, "outcome": "started"}
        ledger.write({"task_id": task_id, "goal_id": goal_id, "remedy": remedy, "try": 1, "of": 1, **record})
        if not before:
            with db.connect(autocommit=True) as conn:
                conn.execute(
                    "UPDATE supervisor.remedy SET created_at = now() + interval '1 hour' WHERE task_id = %s", (task_id,)
                )
        _send(api, task_id, "drive", _as(SERVICE_KEY), why="it can", action="restart")
        return _last(task_id).was_offered

    assert (noted("start_over", before=False), noted("start_over", before=True)) == (True, False)


def test_a_retry_of_muxxys_long_after_the_stop_is_not_taken_for_one_the_table_offers(api, told):  # noqa: F811
    task_id = _of(person("user"), api)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE tasks.task SET status_changed_at = now() - interval '25 hours' WHERE id = %s", (task_id,))
        conn.execute("UPDATE tasks.stop SET at = now() - interval '25 hours' WHERE task_id = %s", (task_id,))
    _drive(api, task_id, "retry")
    assert _last(task_id).was_offered is False


def test_a_start_reads_nothing_for_the_note_until_it_is_saved(api, told, monkeypatch):  # noqa: F811
    order = []
    requeue, session = store.requeue, db.session
    monkeypatch.setattr(store, "requeue", lambda *args, **kwargs: (requeue(*args, **kwargs), order.append("saved"))[0])
    monkeypatch.setattr(db, "session", lambda *args, **kwargs: (order.append("read"), session(*args, **kwargs))[1])
    owner = person("user")
    task_id = _of(owner, api)
    order.clear()
    _send(api, task_id, "retry", _for(owner, "user"))
    assert _last(task_id).was_offered is not None and order.index("saved") < order.index("read")


def test_what_was_offered_is_worked_out_from_the_row_as_every_reader_of_a_task_has_it(api, told, monkeypatch):  # noqa: F811
    """The start keeps its row as the database gave it, so that nothing is worked out of it under the lock."""
    owner = person("user")
    task_id = _of(owner, api)
    with db.connect(autocommit=True) as conn:
        before = store.rows_of(conn, [task_id])[task_id]
    given, just_before = [], noted.facts.just_before
    monkeypatch.setattr(noted.facts, "just_before", lambda row, *args: (given.append(row), just_before(row, *args))[1])
    _send(api, task_id, "retry", _for(owner, "user"))
    assert given == [before]


def test_a_start_is_noted_on_the_stops_it_answered_and_on_no_other_requests(api, offers, monkeypatch):  # noqa: F811
    """A service takes the issue in again with new words, and the task is canceled, while a retry waits for its turn."""
    owner = person("user")
    with db.connect(autocommit=True) as conn:
        body = _task(words="a", goal_id=goal_rows.insert(conn, owner, label=None))
    task_id = api.post("/v1/tasks", json=body, headers=_as(SERVICE_KEY)).json()["id"]
    _move(api, task_id, "running")
    _move(api, task_id, "failed", reason="it broke", reason_kind="sandbox_broke")
    offers(steps.RUN_AGAIN)
    requeue = store.requeue

    def waits(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(store, "requeue", requeue)
        assert api.post("/v1/tasks", json=body | {"words": "b"}, headers=_as(SERVICE_KEY)).status_code == 200
        _move(api, task_id, "canceled")
        return requeue(*args, **kwargs)

    monkeypatch.setattr(store, "requeue", waits)
    _send(api, task_id, "retry", _for(owner, "user"))
    assert [(stop.status, stop.was_offered) for stop in _stops(task_id)] == [("failed", None), ("canceled", True)]


def test_a_cancel_and_the_failure_before_it_have_one_answer_and_an_earlier_stop_keeps_its_own(api, offers):  # noqa: F811
    owner = person("user")
    task_id = _of(owner, api)
    offers(steps.RUN_AGAIN)
    _send(api, task_id, "retry", _for(owner, "user"))
    _move(api, task_id, "running")
    _move(api, task_id, "failed", reason="it broke", reason_kind="sandbox_broke")
    _move(api, task_id, "canceled")
    offers(steps.EDIT_ISSUE)
    _send(api, task_id, "retry", _for(owner, "user"))
    assert [(stop.status, stop.was_offered) for stop in _stops(task_id)] == [
        ("failed", True),
        ("failed", False),
        ("canceled", False),
    ]


def test_a_start_that_is_refused_notes_nothing(api, offers):  # noqa: F811
    owner = person("user")
    offers(steps.START_OVER)
    task_id = _of(owner, api)
    refused = api.post(f"/v1/tasks/{task_id}/restart", json={}, headers=_for(owner, "user"))
    assert refused.status_code == 409 and _last(task_id).was_offered is None


def test_no_connection_is_held_while_events_are_read(api, told, monkeypatch):  # noqa: F811
    held, read, history = [], [], stops.history

    def reads(conn: Any, *args: Any, **kwargs: Any) -> Any:
        held.append(conn)
        try:
            return history(conn, *args, **kwargs)
        finally:
            held.clear()

    monkeypatch.setattr(stops, "history", reads)
    monkeypatch.setattr(told, "read", lambda *_, **filters: read.append(bool(held)) or {"events": []})
    task_id = _of(person("user"), api)
    _drive(api, task_id, "retry")
    assert _last(task_id).was_offered is True
    assert read and not any(read)


@pytest.mark.parametrize(
    "request_, body, step, other",
    (
        ("retry", {}, steps.FIX_AGAIN, steps.MERGE),
        ("retry", {"complexity": "high"}, steps.FIX_STRONGER, steps.FIX_AGAIN),
        ("retry", {"max_usd": 40}, steps.SPEND_MORE, steps.SPEND_AGAIN),
        ("restart", {}, steps.START_OVER, steps.FIX_AGAIN),
        ("merge", {}, steps.MERGE_AS_IS, steps.REVIEW_AGAIN),
    ),
)
def test_each_request_of_a_person_is_noted_as_offered_only_when_a_step_it_may_be_was(
    api,  # noqa: F811
    offers,
    monkeypatch,
    request_,
    body,
    step,
    other,
):
    owner = person("user")
    found = {}
    for name in (step, other):
        task_id = _parked(api, owner)
        _set(task_id, "max_usd", 20)
        offers(name)
        _send(api, task_id, request_, _for(owner, "user"), **body)
        found[name] = _last(task_id).was_offered
    assert found == {step: True, other: False}


def test_a_limit_is_raised_from_the_one_a_task_with_none_of_its_own_runs_with(api, offers, monkeypatch):  # noqa: F811
    from meta_harness.config import advanced

    monkeypatch.setattr(advanced, "no_size_limit", lambda: Decimal(10))
    owner = person("user")
    found = []
    for limit in (15, 10):
        task_id = _of(owner, api, reason="it spent it all", reason_kind="spend_limit")
        _set(task_id, "max_usd", None)
        offers(steps.SPEND_MORE)
        _send(api, task_id, "retry", _for(owner, "user"), max_usd=limit)
        found.append((_last(task_id).answered_by, _last(task_id).was_offered))
    assert found == [(steps.SPEND_MORE, True), (steps.RUN_FROM_START, False)]


def test_the_settings_that_say_whether_a_limit_went_up_are_read_before_the_task_is_locked(api, offers, monkeypatch):  # noqa: F811
    from meta_harness.run_service import task_activities

    limits, stood = task_activities.limits, []

    def reads() -> task_activities.Limits:
        with db.connect() as conn:
            conn.execute("SELECT 1 FROM tasks.task WHERE id = %s FOR UPDATE NOWAIT", (task_id,))
            stood.append(store.get(conn, task_id)["status"])
        return limits()

    monkeypatch.setattr(task_activities, "limits", reads)
    offers(steps.SPEND_MORE)
    owner = person("user")
    task_id = _of(owner, api)
    _set(task_id, "max_usd", 5)
    _send(api, task_id, "retry", _for(owner, "user"), max_usd=7)
    assert stood[0] == "failed" and _last(task_id).answered_by == steps.SPEND_MORE
    task_id = _parked(api, owner)
    stood.clear()
    _send(api, task_id, "restart", _for(owner, "user"), max_usd=7)
    assert "review_unresolved" not in stood, "a start over is one whatever its limit"


@pytest.mark.parametrize(
    "body, own",
    (
        ({"action": "review"}, steps.REVIEW_AGAIN),
        ({"action": "review"}, steps.RESOLVE_AND_MERGE),
        ({"action": "review", "complexity": "high"}, steps.FIX_STRONGER),
        ({"action": "merge"}, steps.MERGE),
        ({"action": "restart"}, steps.START_OVER),
    ),
)
def test_a_start_of_muxxys_own_is_noted_too(api, offers, body, own):  # noqa: F811
    found = []
    for step in (own, steps.FIND_CHANGE):
        task_id = _parked(api, person("user"))
        offers(own=step)
        _send(api, task_id, "drive", _as(SERVICE_KEY), why="it can move on", **body)
        assert _last(task_id).answered_who == "muxxy"
        found.append(_last(task_id).was_offered)
    assert found == [True, False]


def test_an_issue_taken_in_again_is_noted_unless_its_words_are_new(api, offers):  # noqa: F811
    found = {}
    for name, new in (("the same words", {}), ("new words", {"words": "b"}), ("words nobody named", {"words": None})):
        body = _task(words="a")
        task_id = api.post("/v1/tasks", json=body, headers=_as(SERVICE_KEY)).json()["id"]
        _move(api, task_id, "running")
        _move(api, task_id, "failed", reason="it broke", reason_kind="sandbox_broke")
        offers(steps.EDIT_ISSUE)
        again = api.post("/v1/tasks", json=body | new, headers=_as(SERVICE_KEY))
        assert (again.status_code, again.json()["status"]) == (200, "queued")
        found[name] = _last(task_id).was_offered
    assert found == {"the same words": False, "new words": None, "words nobody named": None}


def test_a_service_renews_a_task_that_failed_as_its_issue_came_in_again(api, monkeypatch):  # noqa: F811
    """The status read before the renewal is old by then. Whether the task may be renewed is read under its lock."""
    body = _task(words="a")
    task_id = api.post("/v1/tasks", json=body, headers=_as(SERVICE_KEY)).json()["id"]
    _move(api, task_id, "running")
    create = store.create

    def fails_after(*args: Any, **kwargs: Any) -> Any:
        found = create(*args, **kwargs)
        with db.connect(autocommit=True) as conn:
            store.set_status(conn, task_id, "failed", "it broke", reason_kind="sandbox_broke")
        return found

    monkeypatch.setattr(store, "create", fails_after)
    again = api.post("/v1/tasks", json=body, headers=_as(SERVICE_KEY))
    assert again.json()["status"] == "queued"


def test_a_step_left_out_for_what_could_not_be_read_is_not_noted_as_refused(api, offers):  # noqa: F811
    owner = person("user")
    found = []
    for unread in (("room",), ("model",), ("tier",)):
        task_id = _of(owner, api)
        offers(unread=unread)
        _send(api, task_id, "retry", _for(owner, "user"))
        found.append(_last(task_id).was_offered)
    assert found == [None, False, False], (
        "a failure that no model has read yet is known to be that, and a plain retry needs no tier"
    )


def _breaks(*_: Any, **__: Any) -> Any:
    raise RuntimeError("the table broke")


def _logged(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    return [(each.levelno, each.getMessage()) for each in caplog.records if each.name == "meta_harness.stop_steps"]


def test_a_table_that_fails_stops_no_start_and_is_no_problem_of_muxxys(api, events, monkeypatch, caplog):  # noqa: F811
    monkeypatch.setattr(decide, "offered", _breaks)
    owner = person("user")
    task_id, parked = _of(owner, api), _parked(api, owner)
    with caplog.at_level(logging.INFO):
        _send(api, task_id, "retry", _for(owner, "user"))
        _send(api, parked, "merge", _for(owner, "user"))
    assert [(_last(each).answered_by, _last(each).was_offered) for each in (task_id, parked)] == [
        (steps.RUN_AGAIN, None),
        (steps.MERGE, None),
    ]
    said = [message for level, message in _logged(caplog) if "was not noted" in message and level == logging.INFO]
    assert len(said) == 2 and task_id in said[0] and "RuntimeError: the table broke" in said[0]
    assert not [each for each in caplog.records if each.name.startswith("meta_harness.passes")]


def test_one_more_than_are_worked_out_at_once_is_left_out(api, offers, monkeypatch, caplog):  # noqa: F811
    owner = person("user")
    offers(steps.RUN_AGAIN)
    found = []
    for going in (noted.AT_ONCE - 1, noted.AT_ONCE):
        monkeypatch.setattr(noted, "_going", {object() for _ in range(going)})
        task_id = _of(owner, api)
        with caplog.at_level(logging.INFO):
            _send(api, task_id, "retry", _for(owner, "user"))
        found.append(_last(task_id).was_offered)
    assert found == [True, None]
    assert (logging.INFO, f"{noted._NOT_NOTED % task_id}: {noted.AT_ONCE} others are being worked out") in _logged(
        caplog
    )


def test_the_note_changes_nothing_that_is_answered_or_told(api, events, offers):  # noqa: F811
    owner = person("user")
    seen = []
    for names in ((steps.RUN_AGAIN,), (steps.EDIT_ISSUE,)):
        task_id = _of(owner, api)
        offers(*names)
        answer = api.post(f"/v1/tasks/{task_id}/retry", json={}, headers=_for(owner, "user"))
        told = [(what, sorted(says)) for what, says, about in events.events if about.get("task_id") == task_id]
        seen.append((answer.status_code, answer.json()["status"], answer.json()["resume"], sorted(answer.json()), told))
    assert seen[0] == seen[1] and "was_offered" not in str(seen)
