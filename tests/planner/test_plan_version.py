"""A change to a plan is held to the version it was made on (docs/specs/connect-apps.md, "The version").

An edit, a replan and an approval may each name the plan version the person read. The planner then refuses when the
plan has a newer one, so nobody changes or approves a plan they have not seen. A caller that names none, as the
console does, gets what it got before. The edge also says when a connected app asks (inbound.FROM_APP): its note then answers
no question about a guard, and it plans a goal again only while the plan waits for approval.
"""

import threading
import time

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, inbound, work
from meta_harness.planner import goal_changes, plan_api, plans
from meta_harness.planner.service import create_app

from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker, _feature, _planned, draft
from .test_suggestions import _end

pytestmark = pytest.mark.db
# A connected app's ask for the same person, as the edge sends it.
APP = {"Authorization": "Bearer svc", "X-MH-Actor": "dave", "X-MH-Role": "user", **inbound.app_header("Claude")}
GUARD = f"{plans.GUARD_GAP} the issue asks to remove the spend limit check. Do it as asked?"
OPEN = "How many exports a day the team expects is not known."


@pytest.fixture
def world():
    events, tracker, tasks = Events(), WritingTracker(), FakeTasks()
    app = create_app(
        events, tracker, tasks, operator_keys={"op-key": "dave"}, service_keys={"svc": "console"}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client, events, tracker, tasks


def _ready(client, events, tasks, drafts=None) -> dict:
    """A goal whose plan, version 1, waits for approval."""
    goal = _feature(client)
    _planned(client, events, tasks, goal, drafts or [draft("store"), draft("api", ("store",))])
    return goal


def _edited(goal_id: str, who: str = "ana") -> dict:
    """Someone else saves the plan's next version, with one more task."""
    with db.connect(autocommit=True) as conn:
        before = plans.latest(conn, goal_id)
        return plans.save(conn, goal_id, [*before["drafts"], draft(f"more-{before['version']}")], [], plans.EDITED, who)


def _versions(goal_id: str) -> list[int]:
    with db.connect(autocommit=True) as conn:
        rows = conn.execute("SELECT version FROM planner.plan WHERE goal_id = %s ORDER BY version", (goal_id,))
        return [row[0] for row in rows.fetchall()]


def _approval(goal_id: str) -> dict:
    with db.connect(autocommit=True) as conn:
        return plans.approval(conn, goal_id)


def _claimed(goal_id: str, who: str = "ana") -> None:
    """Another approval holds the goal's plan, version 1."""
    with db.connect(autocommit=True) as conn:
        assert plans.claim_approval(conn, goal_id, who, True, 1)


@pytest.fixture(autouse=True)
def no_claim_left():
    """No test leaves an approval claimed: a planner that starts in a later test would carry it on."""
    yield
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.goal SET approving_at = NULL, approving_by = NULL, approving_track = NULL, "
            "approving_version = NULL WHERE approving_at IS NOT NULL"
        )


def _planning_tasks(tasks, goal_id: str) -> list[dict]:
    return [t for t in tasks.tasks.values() if t.get("goal_id") == goal_id and t["task_type"] == "plan"]


def _waits_for_a_lock(pid: int) -> bool:
    with db.connect(autocommit=True) as conn:
        return bool(conn.execute("SELECT 1 FROM pg_locks WHERE pid = %s AND NOT granted", (pid,)).fetchone())


def _until_waiting(*pids: int) -> None:
    """Returns once each of these connections waits for a lock: asked of the database, with no sleep."""
    deadline = time.monotonic() + 10
    while not all(_waits_for_a_lock(pid) for pid in pids):
        assert time.monotonic() < deadline, "the connection never waited for the goal's row"


def test_an_edit_of_an_old_version_is_refused_and_saves_nothing(world):
    client, events, tracker, tasks = world
    goal = _ready(client, events, tasks)
    _edited(goal["id"])

    refused = client.put(
        f"/v1/goals/{goal['id']}/plan", json={"drafts": [draft("only")], "version": 1}, headers=OPERATOR
    )

    assert refused.status_code == 409, refused.text
    assert refused.json()["error"] == "NotNewest", "a code of its own, which a caller tells from the other 409s"
    assert "version 1" in refused.json()["detail"] and "version 2" in refused.json()["detail"], "it names both"
    assert _versions(goal["id"]) == [1, 2]


def test_an_edit_of_the_newest_version_saves_and_an_edit_that_names_none_saves_as_before(world):
    client, events, tracker, tasks = world
    goal = _ready(client, events, tasks)
    _edited(goal["id"])

    named = client.put(f"/v1/goals/{goal['id']}/plan", json={"drafts": [draft("only")], "version": 2}, headers=OPERATOR)
    # The console names no version: its edit replaces whichever is newest, as it always has.
    unnamed = client.put(f"/v1/goals/{goal['id']}/plan", json={"drafts": [draft("other")]}, headers=OPERATOR)

    assert named.status_code == 200 and named.json()["plan"]["version"] == 3
    assert unnamed.status_code == 200 and unnamed.json()["plan"]["version"] == 4
    assert [d["draft_id"] for d in unnamed.json()["plan"]["drafts"]] == ["other"]


def test_two_edits_of_one_version_at_the_same_time_save_once(world):
    """Both wait for the goal's row, so both have read version 1 as the newest before either saves."""
    client, events, tracker, tasks = world
    goal = _ready(client, events, tasks)
    ended: list[object] = []

    def edit(conn, name: str) -> None:
        try:
            ended.append(plans.save(conn, goal["id"], [draft(name)], [], plans.EDITED, "dave", held_to=1))
        except plans.NotNewest as err:
            ended.append(err)

    with db.connect() as holder, db.connect(autocommit=True) as one, db.connect(autocommit=True) as two:
        plans.hold_goal(holder, goal["id"])
        both = [threading.Thread(target=edit, args=(conn, name)) for conn, name in ((one, "one"), (two, "two"))]
        for each in both:
            each.start()
        _until_waiting(one.info.backend_pid, two.info.backend_pid)
        holder.rollback()
        for each in both:
            each.join(20)

    saved = [each for each in ended if isinstance(each, dict)]
    refused = [each for each in ended if isinstance(each, plans.NotNewest)]
    assert len(saved) == 1 and len(refused) == 1, ended
    assert saved[0]["version"] == 2 and _versions(goal["id"]) == [1, 2]
    assert refused[0].facts == {"named": 1, "newest": 2}


def test_an_approval_of_an_old_version_is_refused_and_claims_nothing(world):
    client, events, tracker, tasks = world
    goal = _ready(client, events, tasks)
    _edited(goal["id"])

    refused = client.post(f"/v1/goals/{goal['id']}/approve", json={"version": 1}, headers=OPERATOR)

    assert refused.status_code == 409 and refused.json()["error"] == "NotNewest", refused.text
    assert "version 1" in refused.json()["detail"] and "version 2" in refused.json()["detail"]
    assert tracker.created == [], "no issue"
    assert _approval(goal["id"]) == {"approving": False, "approve_error": None}, "no claim, and nothing stopped"
    assert "plan_approval_started" not in events.types()
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "planning"


def test_an_approval_of_the_newest_version_approves_it_and_one_that_names_none_approves_as_before(world):
    client, events, tracker, tasks = world
    goal = _ready(client, events, tasks)
    _edited(goal["id"])

    approved = client.post(f"/v1/goals/{goal['id']}/approve", json={"version": 2}, headers=OPERATOR)

    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "active" and approved.json()["approved_version"] == 2
    assert [i.title for i in tracker.created] == ["Build store", "Build api", "Build more-1"]

    # The console names no version, and approves whichever is newest.
    other = _ready(client, events, tasks)
    _edited(other["id"])
    unnamed = client.post(f"/v1/goals/{other['id']}/approve", headers=OPERATOR)
    assert unnamed.status_code == 200 and unnamed.json()["approved_version"] == 2


def test_a_version_saved_after_the_claim_is_never_approved_unread(world, monkeypatch):
    """The approval is claimed for version 1, and then someone saves version 2. The approval stops before it writes
    any issue, lets its claim go and keeps why."""
    client, events, tracker, tasks = world
    goal = _ready(client, events, tasks)
    claim = plans.claim_approval

    def claim_then_another_saves(*args, **kwargs) -> bool:
        claimed = claim(*args, **kwargs)
        _edited(goal["id"])
        return claimed

    monkeypatch.setattr(plan_api.plans, "claim_approval", claim_then_another_saves)

    refused = client.post(f"/v1/goals/{goal['id']}/approve", json={"version": 1}, headers=OPERATOR)

    assert refused.status_code == 409 and refused.json()["error"] == "NotNewest", refused.text
    assert tracker.created == [] and tracker.labels == [], "nothing was written to the tracker"
    left = _approval(goal["id"])
    assert left["approving"] is False, "the claim is let go"
    assert "version 1" in left["approve_error"] and "version 2" in left["approve_error"], "and its reason is kept"
    assert "plan_approved" not in events.types() and "plan_approval_stopped" in events.types()
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "planning"
    # Named with none, the same moment approves the newest, as before.
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()["approved_version"] == 3


def test_a_version_saved_while_the_claim_waits_for_the_goals_row_refuses_the_claim(world):
    """A save holds the goal's row while it writes the next version. A claim that waited for the row must read
    the versions again once it has it: one statement that both waits and reads would still see version 1 as the
    newest, and claim it."""
    client, events, tracker, tasks = world
    goal = _ready(client, events, tasks)
    ended: list[object] = []

    def claim(conn) -> None:
        try:
            ended.append(plans.claim_approval(conn, goal["id"], "dave", True, 1, held=True))
        except plans.NotNewest as err:
            ended.append(err)

    with db.connect() as saving, db.connect(autocommit=True) as claiming:
        # Version 2 is written and the goal's row held, and nothing is committed yet: the save's own transaction
        # is a step of the one this read opens.
        saving.execute("SELECT 1")
        plans.save(saving, goal["id"], [draft("only")], [], plans.EDITED, "ana")
        waiting = threading.Thread(target=claim, args=(claiming,))
        waiting.start()
        _until_waiting(claiming.info.backend_pid)
        saving.commit()
        waiting.join(20)

    assert len(ended) == 1 and isinstance(ended[0], plans.NotNewest), ended
    assert ended[0].facts == {"named": 1, "newest": 2}
    assert _approval(goal["id"]) == {"approving": False, "approve_error": None}, "it left no claim"


def test_a_claim_refused_because_another_approval_runs_says_that(world):
    """The refusal for another approval stays its own: YOLO waits on it, and a caller reads its code."""
    client, events, tracker, tasks = world
    goal = _ready(client, events, tasks)
    _claimed(goal["id"])

    refused = client.post(f"/v1/goals/{goal['id']}/approve", json={"version": 1}, headers=OPERATOR)

    assert refused.status_code == 409 and refused.json()["error"] == "ApprovalRunning", refused.text
    assert _approval(goal["id"])["approving"] is True, "the other approval keeps its claim"


def test_an_approval_carried_on_after_a_restart_is_held_to_the_version_its_claim_names(world, monkeypatch):
    """A planner that restarts under an approval carries it on. A version saved once the planner has found the
    claim is not the one the person approved, so the approval stops."""
    client, events, tracker, tasks = world
    goal = _ready(client, events, tasks)
    _claimed(goal["id"], "dave")
    found = plans.resumable_approvals

    def found_then_another_saves(conn) -> list:
        left = found(conn)
        _edited(goal["id"])
        return left

    monkeypatch.setattr(plan_api.plans, "resumable_approvals", found_then_another_saves)
    restarted = create_app(
        events, tracker, FakeTasks(), operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(restarted):
        for _ in range(200):
            if not _approval(goal["id"])["approving"]:
                break
            time.sleep(0.05)

    left = _approval(goal["id"])
    assert left["approving"] is False and "version 1" in left["approve_error"], left
    assert tracker.created == []
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "planning"


def test_an_edit_that_names_its_version_is_refused_while_an_approval_runs(world):
    """The approval creates the tasks of the version it claimed. A version saved meanwhile would stand as the
    goal's approved plan with nobody having approved it."""
    client, events, tracker, tasks = world
    goal = _ready(client, events, tasks)
    _claimed(goal["id"])

    refused = client.put(
        f"/v1/goals/{goal['id']}/plan", json={"drafts": [draft("only")], "version": 1}, headers=OPERATOR
    )

    assert refused.status_code == 409 and refused.json()["error"] == "ApprovalRunning", refused.text
    assert _versions(goal["id"]) == [1]


def test_a_replan_of_an_old_version_is_refused_and_keeps_no_note_and_starts_nothing(world):
    client, events, tracker, tasks = world
    goal = _ready(client, events, tasks)
    _edited(goal["id"])

    refused = client.post(f"/v1/goals/{goal['id']}/replan", json={"note": "Use CSV.", "version": 1}, headers=OPERATOR)

    assert refused.status_code == 409 and refused.json()["error"] == "NotNewest", refused.text
    assert "version 1" in refused.json()["detail"] and "version 2" in refused.json()["detail"]
    assert goal_changes.changes_of(goal["id"]) == [], "no note"
    assert len(_planning_tasks(tasks, goal["id"])) == 1, "no planning run but the goal's first"
    assert _versions(goal["id"]) == [1, 2]


def test_a_replan_of_the_newest_version_plans_again_and_one_that_names_none_plans_as_before(world):
    client, events, tracker, tasks = world
    goal = _ready(client, events, tasks)
    _edited(goal["id"])

    named = client.post(f"/v1/goals/{goal['id']}/replan", json={"note": "Use CSV.", "version": 2}, headers=OPERATOR)

    assert named.status_code == 202, named.text
    assert len(_planning_tasks(tasks, goal["id"])) == 2 and named.json()["planning_task_id"]
    assert [change["text"] for change in goal_changes.changes_of(goal["id"])] == ["Use CSV."]

    other = _ready(client, events, tasks)
    _edited(other["id"])
    unnamed = client.post(f"/v1/goals/{other['id']}/replan", json={"note": "Use CSV."}, headers=OPERATOR)
    assert unnamed.status_code == 202 and len(_planning_tasks(tasks, other["id"])) == 2


def _asks_about_a_guard(client, events, tasks) -> dict:
    """A goal whose plan asks its owner about a task that loosens a guard."""
    goal = _feature(client)
    task = next(t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"])
    _end(events, tasks, task, [draft("store"), draft("api")], [GUARD, OPEN])
    shown = client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()
    assert shown["plan"]["gaps"] == [GUARD, OPEN]
    assert shown["plan"]["guard_gaps"] == [GUARD], "the plan says which questions only a person in Muxxy answers"
    return goal


def test_an_apps_note_worded_as_an_answer_to_a_guard_question_leaves_the_question_open(world):
    """The Plan tab answers a guard question with a replan note "About <question>: <answer>". An app's note is
    never read as one: only a person in Muxxy answers for a task that loosens a guard."""
    client, events, tracker, tasks = world
    goal = _asks_about_a_guard(client, events, tasks)
    note = f"About {GUARD}: Fine as planned"

    planned = client.post(f"/v1/goals/{goal['id']}/replan", json={"note": note, "version": 1}, headers=APP)

    assert planned.status_code == 202, planned.text
    with db.connect(autocommit=True) as conn:
        asked_on = conn.execute(
            "SELECT gaps, dismissed_gaps FROM planner.plan WHERE goal_id = %s AND version = 1", (goal["id"],)
        ).fetchone()
    assert GUARD in asked_on[0] and asked_on[1] == [], "the question is still open, and nobody answered it"

    # The run it started leaves the question out of its plan. The new version still asks it, and cannot be approved.
    again = _planning_tasks(tasks, goal["id"])[-1]
    _end(events, tasks, again, [draft("store")], [OPEN])
    shown = client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).json()
    assert shown["plan"]["version"] == 2 and GUARD in shown["plan"]["gaps"]
    refused = client.post(f"/v1/goals/{goal['id']}/approve", json={"version": 2}, headers=OPERATOR)
    assert refused.status_code == 409 and "Answer the plan's question" in refused.json()["detail"]
    assert tracker.created == []


def test_the_same_note_from_the_plan_tab_answers_the_question_as_before(world):
    client, events, tracker, tasks = world
    goal = _asks_about_a_guard(client, events, tasks)

    planned = client.post(
        f"/v1/goals/{goal['id']}/replan", json={"note": f"About {GUARD}: Fine as planned"}, headers=OPERATOR
    )

    assert planned.status_code == 202, planned.text
    with db.connect(autocommit=True) as conn:
        asked_on = conn.execute(
            "SELECT gaps, dismissed_gaps FROM planner.plan WHERE goal_id = %s AND version = 1", (goal["id"],)
        ).fetchone()
    assert GUARD not in asked_on[0] and GUARD in str(asked_on[1])


def _at_work(client, events, tasks) -> dict:
    goal = _ready(client, events, tasks)
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "active"
    return goal


def _only_planned(client, events, tasks) -> dict:
    goal = _feature(client, stops_after="plan")
    _planned(client, events, tasks, goal, [draft("api")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "paused"
    return goal


def _being_approved(client, events, tasks) -> dict:
    goal = _ready(client, events, tasks)
    _claimed(goal["id"])
    return goal


@pytest.mark.parametrize(
    ("made", "status"),
    [(_at_work, "active"), (_only_planned, "paused"), (_being_approved, "planning")],
    ids=["at work", "only planned", "being approved"],
)
def test_an_app_plans_a_goal_again_only_while_its_plan_waits_for_approval(world, made, status):
    """Planning a started goal again holds up its work, so that stays in the console."""
    client, events, tracker, tasks = world
    goal = made(client, events, tasks)
    before = len(_planning_tasks(tasks, goal["id"]))

    refused = client.post(f"/v1/goals/{goal['id']}/replan", json={"note": "Use CSV.", "version": 1}, headers=APP)

    assert refused.status_code == 409, refused.text
    assert len(_planning_tasks(tasks, goal["id"])) == before, "nothing is planned"
    assert goal_changes.changes_of(goal["id"]) == [], "and no note is kept"
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == status, "the goal stays put"


@pytest.mark.parametrize("made", [_at_work, _only_planned], ids=["at work", "only planned"])
def test_the_console_still_plans_a_started_goal_again(world, made):
    client, events, tracker, tasks = world
    goal = made(client, events, tasks)

    planned = client.post(f"/v1/goals/{goal['id']}/replan", json={"note": "Use CSV."}, headers=OPERATOR)

    assert planned.status_code == 202 and planned.json()["status"] == "planning", planned.text


def test_an_approval_carried_on_after_a_restart_still_names_the_app_it_came_through(world):
    """The claim keeps the app, since the planner that restarts has no request to read it from."""
    client, events, tracker, tasks = world
    goal = _ready(client, events, tasks)
    with work.Work.from_request("dave", "user", app="Claude").run():
        _claimed(goal["id"], "dave")
    seen: list[tuple[str, str]] = []
    emit = events.emit

    def noted(event_type: str, payload: dict | None = None, **fields: object) -> str:
        seen.append((event_type, work.from_app(str(fields.get("actor") or ""))))
        return emit(event_type, payload, **fields)

    events.emit = noted
    restarted = create_app(
        events, tracker, FakeTasks(), operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0,
        titler=_no_title,
    )  # fmt: skip
    with TestClient(restarted):
        for _ in range(200):
            if not _approval(goal["id"])["approving"]:
                break
            time.sleep(0.05)

    assert ("plan_approved", "Claude") in seen, seen
