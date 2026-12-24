"""What the Task API notes on a stop before a retry moves the task: whether the table of a stopped task's steps offered
that step (stop_steps/noted.py). Nothing a person or Muxxy asks for is refused, changed or held up by it."""

import logging
import time
from decimal import Decimal
from typing import Any

import pytest

from meta_harness import db, stop_steps
from meta_harness.stop_steps import noted, steps
from meta_harness.stop_steps.stops import Stop
from meta_harness.tasks import store

from .test_read_only_tasks import _for
from .test_stop_routes import PR, _move, _of, _stops, nobody_asking  # noqa: F401
from .test_task_service import SERVICE_KEY, _as, _task, api, events, migrated  # noqa: F401
from read_only import person

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def time_enough(monkeypatch):
    """A busy machine is no slow reading, and one test's slow reading holds up no other's."""
    monkeypatch.setattr(noted, "WITHIN", 60.0)
    monkeypatch.setattr(noted, "_rests_until", 0.0)


@pytest.fixture
def offers(monkeypatch):
    """What the table offers in place of its own reading: the names of a person's steps, Muxxy's own step, and what
    could not be read."""

    def set_to(*names: str, own: str = "", unread: tuple[str, ...] = ()) -> None:
        def of(tasks: Any, *_: Any) -> dict[str, Any]:
            from meta_harness.stop_steps.decide import Next, Offered

            found = Next(None, "", "nothing", "holds", "", own=own, steps=tuple(map(Offered, names)), unread=unread)
            return {task["id"]: found for task in tasks}

        monkeypatch.setattr(stop_steps, "of", of)

    return set_to


def _last(task_id: str) -> Stop:
    return _stops(task_id)[-1]


def _parked(api: Any, owner: str) -> str:  # noqa: F811
    task_id = _of(owner, api, "running")
    _move(api, task_id, "running", pr_url=PR, head_sha="opened")
    _move(api, task_id, "review_unresolved", reason="no", reason_kind="fix_rounds_used", pull_head="h", work_sha="w")
    return task_id


def _send(api: Any, task_id: str, request: str, headers: dict[str, str], **body: Any) -> None:  # noqa: F811
    sent = api.post(f"/v1/tasks/{task_id}/{request}", json=body, headers=headers)
    assert sent.status_code == 202, sent.text


def test_a_persons_retry_keeps_what_the_table_offered_before_the_task_moved(api, events, monkeypatch):  # noqa: F811
    from meta_harness.run_service import routing

    monkeypatch.setattr(routing, "runs_on", lambda tier, email: False)
    monkeypatch.setattr(events, "read", lambda *_, **__: {"events": []}, raising=False)
    owner = person("user")
    # A one-off that Muxxy tries again itself: that is its own next step.
    task_id = _of(owner, api)
    _send(api, task_id, "retry", _for(owner, "user"))
    assert (_last(task_id).answered_by, _last(task_id).was_offered) == (steps.RUN_AGAIN, True)
    # A task with no key would stop the same way.
    task_id = _of(owner, api, reason="no key", reason_kind="NoModelKey", reason_facts={})
    _send(api, task_id, "retry", _for(owner, "user"))
    assert (_last(task_id).answered_who, _last(task_id).was_offered) == (owner, False)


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
        with db.connect(autocommit=True) as conn:
            conn.execute("UPDATE tasks.task SET max_usd = 20 WHERE id = %s", (task_id,))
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
        with db.connect(autocommit=True) as conn:
            conn.execute("UPDATE tasks.task SET max_usd = NULL WHERE id = %s", (task_id,))
        offers(steps.SPEND_MORE)
        _send(api, task_id, "retry", _for(owner, "user"), max_usd=limit)
        found.append((_last(task_id).answered_by, _last(task_id).was_offered))
    assert found == [(steps.SPEND_MORE, True), (steps.RUN_FROM_START, False)]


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


def test_a_service_renews_a_task_that_failed_as_its_issue_came_in_again(api, offers, monkeypatch):  # noqa: F811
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
    assert _last(task_id).was_offered is None, "it was running when it was read"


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


def test_a_table_that_fails_stops_no_start_and_is_logged(api, events, monkeypatch, caplog):  # noqa: F811
    monkeypatch.setattr(stop_steps, "of", _breaks)
    owner = person("user")
    task_id, parked = _of(owner, api), _parked(api, owner)
    with caplog.at_level(logging.WARNING, logger="meta_harness.stop_steps"):
        _send(api, task_id, "retry", _for(owner, "user"))
        _send(api, parked, "merge", _for(owner, "user"))
    assert [(_last(each).answered_by, _last(each).was_offered) for each in (task_id, parked)] == [
        (steps.RUN_AGAIN, None),
        (steps.MERGE, None),
    ]
    logged = [each.getMessage() for each in caplog.records if each.name == "meta_harness.stop_steps"]
    assert len(logged) == 2 and task_id in logged[0] and "RuntimeError: the table broke" in logged[0]


def test_a_slow_table_holds_a_start_up_no_longer_than_its_limit_and_not_the_next_one(
    api,  # noqa: F811
    monkeypatch,
    caplog,
):
    asked = []

    def slow(tasks: Any, *_: Any) -> dict[str, Any]:
        asked.append(tasks[0]["id"])
        time.sleep(1.5)
        return _breaks()

    owner = person("user")
    first, second = _of(owner, api), _of(owner, api)
    monkeypatch.setattr(stop_steps, "of", slow)
    monkeypatch.setattr(noted, "WITHIN", 0.05)
    with caplog.at_level(logging.WARNING, logger="meta_harness.stop_steps"):
        _send(api, first, "retry", _for(owner, "user"))
        _send(api, second, "retry", _for(owner, "user"))
    assert [_last(each).was_offered for each in (first, second)] == [None, None]
    assert asked == [first], "the thread of a slow one still runs, so the next start asks for none"
    assert "took longer than 0.05 seconds" in caplog.text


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
