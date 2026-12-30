"""Every start of a task is checked under its lock (stop_steps/checked.py), over HTTP against the real Task API: a task
that nothing moved starts as before, one that moved after its caller read it does not, two starts give one run, and no
other system is asked while the task's row is locked."""

import threading
from collections.abc import Callable
from typing import Any

import pytest

from meta_harness import db, errors, remote
from meta_harness.stop_steps import checked, stops
from meta_harness.stop_steps.checked import Seen
from meta_harness.tasks import refreshing, store
from meta_harness.tasks.client import TaskApiError

from .test_read_only_tasks import _for
from .test_stop_routes import PR, _move, _of, _stops, nobody_asking  # noqa: F401
from .test_task_service import SERVICE_KEY, _as, _task, api, events, migrated  # noqa: F401
from .test_was_offered import told  # noqa: F401
import goal_rows
from read_only import person

pytestmark = pytest.mark.db

SERVICE = _as(SERVICE_KEY)
GOES = {"state": "go", "why": "", "waits": [], "written": False}
Meanwhile = Callable[[Callable[[], Any]], None]


@pytest.fixture
def meanwhile(monkeypatch) -> Meanwhile:
    """Sets what else happens once, after the next start has read the task and before it takes the task's lock."""

    def set_to(act: Callable[[], Any]) -> None:
        left = [act]

        def ask(task_id: str, anew: bool, by_person: bool) -> dict[str, Any]:
            if left:
                left.pop()()
            return dict(GOES)

        monkeypatch.setattr(refreshing, "ask", ask)

    return set_to


def _parked(api: Any, owner: str, status: str = "review_unresolved") -> str:  # noqa: F811
    """A task that stopped with its pull request open."""
    task_id = _of(owner, api, "running")
    _move(api, task_id, "running", pr_url=PR, head_sha="opened")
    _move(api, task_id, status, reason="no", reason_kind="fix_rounds_used", pull_head="h", work_sha="w")
    return task_id


def _drive(api: Any, task_id: str, action: str = "retry", **said: Any) -> Any:  # noqa: F811
    body = {"action": action, "why": "it is fixed", "spent_usd": "0", **said}
    return api.post(f"/v1/tasks/{task_id}/drive", json=body, headers=SERVICE)


def _press(api: Any, task_id: str, owner: str, press: str = "retry") -> Any:  # noqa: F811
    return api.post(f"/v1/tasks/{task_id}/{press}", json={}, headers=_for(owner, "user"))


def _read(api: Any, task_id: str) -> dict[str, Any]:  # noqa: F811
    return api.get(f"/v1/tasks/{task_id}", headers=SERVICE).json()


def _seen(api: Any, task_id: str) -> dict[str, Any]:  # noqa: F811
    """The task as another service reads it and sends it back."""
    return Seen.of(_read(api, task_id)).sent()


def _says(api: Any, task_id: str, reason: str = "no key", kind: str = "NoModelKey") -> None:  # noqa: F811
    """The task stays failed, for another reason."""
    _move(api, task_id, "failed", reason=reason, reason_kind=kind)


# A task that nothing moved starts


@pytest.mark.parametrize("press", ["retry", "restart", "merge"])
def test_a_persons_press_starts_a_task_that_nothing_moved(api, press: str):  # noqa: F811
    owner = person("user")
    task_id = _parked(api, owner, "review_unresolved")
    sent = _press(api, task_id, owner, press)
    assert sent.status_code == 202, sent.text
    assert (sent.json()["status"], sent.json()["retries"]) == ("queued", 1)


@pytest.mark.parametrize("action", ["merge", "review", "restart"])
def test_the_task_managers_start_of_a_task_that_nothing_moved(api, action: str):  # noqa: F811
    task_id = _parked(api, person("user"), "review_unresolved")
    sent = _drive(api, task_id, action, seen=_seen(api, task_id))
    assert sent.status_code == 202, sent.text


def test_what_a_service_read_from_a_list_compares_equal_to_the_task(api):  # noqa: F811
    task_id = _of(person("user"), api)
    goal = _read(api, task_id)["goal_id"]
    [listed] = api.get(f"/v1/tasks?goal_id={goal}", headers=SERVICE).json()["tasks"]
    with db.connect() as conn:
        assert Seen.of(listed) == Seen.of(store.get(conn, task_id))
    assert _drive(api, task_id, seen=Seen.of(listed).sent()).status_code == 202


def test_reading_a_task_and_what_is_kept_beside_it_are_no_change_of_it(api):  # noqa: F811
    owner = person("user")
    task_id = _of(owner, api)
    seen = _seen(api, task_id)
    api.get(f"/v1/tasks/{task_id}", headers=_for(owner, "user"))
    api.get("/v1/tasks", headers=_for(owner, "user"))
    text = {"title": "New", "description": "New words", "acceptance_checks": [], "depends_on": [], "words": "w2"}
    for path, body in (
        ("waits_on", {"refs": ["github:o/r#1"]}),
        ("name", {"name": "cap"}),
        ("pressed", {"step": "edit_issue"}),
        ("text", {**text, "seen": seen}),
    ):
        kept = api.post(
            f"/v1/tasks/{task_id}/{path}", json=body, headers=_for(owner, "user") if path == "pressed" else SERVICE
        )
        assert kept.status_code == 200, f"{path}: {kept.text}"
    assert _drive(api, task_id, seen=seen).status_code == 202


def test_a_service_from_before_the_check_starts_a_task_as_it_did(api):  # noqa: F811
    task_id = _of(person("user"), api)
    assert _drive(api, task_id).status_code == 202


# One that moved does not


@pytest.mark.parametrize("press", ["retry", "restart"])
def test_a_press_on_a_task_that_changed_is_refused_with_its_steps_now(api, told, meanwhile: Meanwhile, press: str):  # noqa: F811
    owner = person("user")
    task_id = _parked(api, owner, "failed")
    # Muxxy has used its own tries, so the person has theirs.
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE tasks.task SET drives = %s WHERE id = %s", (store.MAX_DRIVES, task_id))
    meanwhile(lambda: _says(api, task_id, "it broke", "sandbox_broke"))
    refused = _press(api, task_id, owner, press)
    assert refused.status_code == 409
    body = refused.json()
    assert (body["detail"], body["error"]) == (checked.CHANGED, "NotOffered")
    assert body["next"] and all(set(each) == {"step", "label", "by", "about"} for each in body["next"])
    assert (_read(api, task_id)["status"], _read(api, task_id)["retries"]) == ("failed", 0)
    assert _stops(task_id)[-1].answered_at is None
    assert _press(api, task_id, owner, press).status_code == 202, "asked again from what the task is now, it starts"


def test_the_task_managers_start_of_a_task_that_changed_is_refused(api):  # noqa: F811
    task_id = _of(person("user"), api)
    seen = _seen(api, task_id)
    _says(api, task_id)
    refused = _drive(api, task_id, seen=seen)
    assert (refused.status_code, refused.json()["detail"]) == (409, checked.CHANGED)
    # It came back to the same status on another go, for the same reason.
    seen = _seen(api, task_id)
    assert _drive(api, task_id).status_code == 202
    _move(api, task_id, "running")
    _says(api, task_id)
    assert _drive(api, task_id, seen=seen).status_code == 409
    assert _read(api, task_id)["retries"] == 1


# Two starts, one run


@pytest.mark.overlapping
@pytest.mark.parametrize("other", ["press", "drive"])
def test_two_starts_at_once_give_one_run(api, monkeypatch, other: str):  # noqa: F811
    """Both have read the task before either takes its lock."""
    owner = person("user")
    task_id = _of(owner, api)
    both = threading.Barrier(2, timeout=30)

    def ask(*_: Any) -> dict[str, Any]:
        both.wait()
        return dict(GOES)

    monkeypatch.setattr(refreshing, "ask", ask)
    second = {"press": lambda: _press(api, task_id, owner), "drive": lambda: _drive(api, task_id)}[other]
    answers: list[Any] = []
    threads = [
        threading.Thread(target=lambda act=act: answers.append(act()))
        for act in (lambda: _press(api, task_id, owner), second)
    ]
    threads[0].start()
    threads[1].start()
    threads[0].join(60)
    threads[1].join(60)
    assert sorted(answer.status_code for answer in answers) == [202, 409]
    [refused] = [answer for answer in answers if answer.status_code == 409]
    assert refused.json()["next"] == [], "the task is queued, so it has no step to press"
    assert (_read(api, task_id)["status"], _read(api, task_id)["retries"]) == ("queued", 1)


@pytest.mark.parametrize("start", ["press", "drive"])
def test_a_split_that_begins_after_the_task_was_read_refuses_its_start(api, meanwhile: Meanwhile, start: str):  # noqa: F811
    owner = person("user")
    task_id = _of(owner, api)
    split: list[str] = []

    def begin() -> None:
        begun = api.post(f"/v1/tasks/{task_id}/splitting", json={"action": "start"}, headers=SERVICE)
        split.append(begun.json()["splitting_id"])

    meanwhile(begin)
    refused = _press(api, task_id, owner) if start == "press" else _drive(api, task_id)
    assert (refused.status_code, refused.json()["detail"]) == (409, checked.SPLITTING)
    assert _read(api, task_id)["status"] == "failed"
    ended = {"action": "end", "splitting_id": split[0]}
    assert api.post(f"/v1/tasks/{task_id}/splitting", json=ended, headers=SERVICE).status_code == 200
    assert _press(api, task_id, owner).status_code == 202


# No other system is asked under the lock


def _is_free(task_id: str) -> None:
    """Fails when somebody holds the task's row."""
    with db.connect(autocommit=True) as conn:
        conn.execute("SELECT 1 FROM tasks.task WHERE id = %s FOR UPDATE NOWAIT", (task_id,))


@pytest.mark.parametrize("start", ["retry", "restart", "drive"])
def test_the_planner_is_asked_before_the_task_is_locked(api, meanwhile: Meanwhile, start: str):  # noqa: F811
    owner = person("user")
    task_id = _parked(api, owner)
    asked: list[str] = []
    meanwhile(lambda: (asked.append(task_id), _is_free(task_id)))
    sent = _drive(api, task_id, "restart") if start == "drive" else _press(api, task_id, owner, start)
    assert sent.status_code == 202, sent.text
    assert asked == [task_id]


def test_the_limits_of_a_retry_with_a_new_budget_are_read_before_the_task_is_locked(api, monkeypatch):  # noqa: F811
    from meta_harness.run_service import task_activities

    owner = person("user")
    task_id = _of(owner, api)
    limits, reads = task_activities.limits, []

    def read() -> Any:
        _is_free(task_id)
        reads.append(task_id)
        return limits()

    monkeypatch.setattr(task_activities, "limits", read)
    sent = api.post(f"/v1/tasks/{task_id}/retry", json={"max_usd": 20}, headers=_for(owner, "user"))
    assert sent.status_code == 202 and reads


def test_a_merge_asks_nothing_of_its_issue(api, meanwhile: Meanwhile):  # noqa: F811
    owner = person("user")
    asked: list[str] = []
    meanwhile(lambda: asked.append("asked"))
    assert _press(api, _parked(api, owner), owner, "merge").status_code == 202
    assert _drive(api, _parked(api, owner), "merge").status_code == 202
    assert asked == []


# What its issue says of the start


def test_a_start_whose_issue_waits_for_another_blocks_the_task(api, monkeypatch):  # noqa: F811
    owner = person("user")
    pressed, driven = _of(owner, api), _of(owner, api)
    monkeypatch.setattr(refreshing, "ask", lambda *_: GOES | {"state": "blocked", "waits": ["github:o/r#4"]})
    for sent in (_press(api, pressed, owner), _drive(api, driven)):
        assert sent.status_code == 202
        assert (sent.json()["status"], sent.json()["waits_on"]) == ("blocked", ["github:o/r#4"])


def test_only_a_persons_press_is_refused_for_what_its_issue_says(api, monkeypatch):  # noqa: F811
    """The Task Manager's own start waits in the queue, where the task's page says why (scheduler/admission.py)."""
    owner = person("user")
    task_id = _of(owner, api)
    monkeypatch.setattr(refreshing, "ask", lambda *_: GOES | {"state": "held", "why": "somebody moved its issue"})
    refused = _press(api, task_id, owner)
    assert (refused.status_code, refused.json()["detail"]) == (409, "Nothing was started: somebody moved its issue")
    assert _drive(api, task_id).status_code == 202


@pytest.mark.parametrize("start", ["press", "drive"])
def test_a_start_is_refused_while_the_planner_does_not_answer(api, monkeypatch, start: str):  # noqa: F811
    owner = person("user")
    task_id = _of(owner, api)

    def down(*_: Any) -> dict[str, Any]:
        raise remote.Unreachable("planner", "/v1/refresh")

    monkeypatch.setattr(refreshing, "ask", down)
    refused = _press(api, task_id, owner) if start == "press" else _drive(api, task_id)
    assert refused.status_code == 502
    assert refused.json()["detail"] == (
        "Muxxy could not check the task's issue, so nothing was started. Try again in a minute"
    )
    assert (_read(api, task_id)["status"], _read(api, task_id)["retries"]) == ("failed", 0)


def test_a_planner_from_before_the_refresh_starts_the_task_with_the_text_it_has(api, monkeypatch):  # noqa: F811
    owner = person("user")
    task_id = _of(owner, api)

    def unknown(*_: Any) -> dict[str, Any]:
        raise TaskApiError(404, "Not Found")

    monkeypatch.setattr(refreshing, "ask", unknown)
    assert _press(api, task_id, owner).status_code == 202


# An issue submitted again


def _submitted(api: Any, task_id: str, **said: Any) -> Any:  # noqa: F811
    task = _read(api, task_id)
    body = _task(external_ref=task["external_ref"], goal_id=task["goal_id"], title="As it is now", words="w9", **said)
    return api.post("/v1/tasks", json=body, headers=SERVICE)


@pytest.mark.parametrize("renews", ["retake", "plan", "other_goal", "taken_back", "undo_split"])
def test_a_canceled_task_whose_issue_is_submitted_again_is_made_over(api, renews: str):  # noqa: F811
    task_id = _of(person("user"), api, "canceled")
    assert _submitted(api, task_id, renews=renews).json()["title"] == "As it is now"
    assert _read(api, task_id)["status"] == "queued"


def test_a_canceled_task_that_ran_again_since_it_was_read_is_not_made_over(api):  # noqa: F811
    owner = person("user")
    task_id = _of(owner, api, "canceled")
    seen = _seen(api, task_id)
    assert _press(api, task_id, owner).status_code == 202
    _move(api, task_id, "running")
    _says(api, task_id)
    refused = _submitted(api, task_id, renews="retake", seen=seen)
    assert (refused.status_code, refused.json()["detail"]) == (409, checked.CHANGED)
    # Canceled again, it stands where it was read, at another go.
    _move(api, task_id, "canceled")
    assert _submitted(api, task_id, renews="retake", seen=seen).status_code == 409
    assert _read(api, task_id)["title"] != "As it is now"
    assert _submitted(api, task_id, renews="retake", seen=_seen(api, task_id)).json()["title"] == "As it is now"


def test_a_service_from_before_renews_makes_a_task_over_as_it_did(api):  # noqa: F811
    task_id = _of(person("user"), api, "canceled")
    assert _submitted(api, task_id).is_success and _read(api, task_id)["status"] == "queued"


def test_muxxy_takes_up_no_canceled_task_whose_issue_is_being_split(api):  # noqa: F811
    task_id = _of(person("user"), api, "canceled")
    api.post(f"/v1/tasks/{task_id}/splitting", json={"action": "start"}, headers=SERVICE)
    refused = _submitted(api, task_id, renews="retake")
    assert (refused.status_code, refused.json()["detail"]) == (409, checked.SPLITTING)
    assert _read(api, task_id)["status"] == "canceled"
    # A person who undid the split decided it, and so does a plan.
    assert _submitted(api, task_id, renews="undo_split").is_success
    assert _read(api, task_id)["status"] == "queued"


# The status route


@pytest.mark.parametrize("status", ["failed", "canceled", "ready", "review_unresolved"])
def test_a_status_starts_no_stopped_task(api, status: str):  # noqa: F811
    task_id = _of(person("user"), api, status)
    refused = api.post(f"/v1/tasks/{task_id}/status", json={"status": "queued"}, headers=SERVICE)
    assert refused.status_code == 409 and _read(api, task_id)["status"] == status


def test_a_status_for_a_task_as_it_was_read_is_refused_once_it_moved_and_not_for_a_new_reason(api):  # noqa: F811
    task_id = _of(person("user"), api, "running")
    seen = _seen(api, task_id)
    _move(api, task_id, "running", reason="its checks run", reason_kind="run_started")
    body = {"status": "closed", "reason": "its pull request merged", "seen": seen}
    path = f"/v1/tasks/{task_id}/status"
    _move(api, task_id, "running", pr_url=PR)
    assert api.post(path, json=body, headers=SERVICE).status_code == 409, "it has another pull request"
    seen = _seen(api, task_id)
    _move(api, task_id, "running", reason="its review runs", reason_kind="run_started")
    assert api.post(path, json=body | {"seen": seen}, headers=SERVICE).status_code == 200


# The check itself


def test_a_check_outside_a_transaction_is_a_fault_and_nothing_else_makes_one(api):  # noqa: F811
    task_id = _of(person("user"), api)
    with db.connect(autocommit=True) as conn:
        with pytest.raises(errors.Fault, match="inside the transaction"):
            checked.check(conn, task_id, "retry", stops.MUXXY, Seen.of(store.get(conn, task_id)))
    with pytest.raises(errors.Fault, match="Only stop_steps.checked.check"):
        checked.Checked("retry", "ana", {"id": task_id})


def test_a_refused_start_reads_only_what_its_person_may(api, meanwhile: Meanwhile):  # noqa: F811
    """The row rules hold for the steps a refusal names, as they do for the start."""
    owner, other = person("user"), person("user")
    with db.connect(autocommit=True) as conn:
        assert goal_rows.insert(conn, other, label=None)
    task_id = _of(owner, api)
    meanwhile(lambda: _says(api, task_id))
    assert _press(api, task_id, other).status_code == 404
    assert "next" in _press(api, task_id, owner).json()
