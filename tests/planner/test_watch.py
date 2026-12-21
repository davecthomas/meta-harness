# Created by the meta-harness in run t-69e7104d7361:run-2 on harness:pi-careful/claude:claude-opus-5-5.

"""A goal that watches a label (docs/technical-design.md, "Watching a label"; planner/watch.py)."""

import asyncio
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, errors, work
from meta_harness.config import store as config_store
from meta_harness.planner import plans, store, watch
from meta_harness.planner.service import create_app
from meta_harness.run_service.paths import REPO_ROOT

from .test_planner import OPERATOR, REPO, Events, FakeTasks, FakeTracker, _label, _no_title, _number, migrated, registry  # noqa: F401
from .test_planner import look_ended, looks

pytestmark = pytest.mark.db
OTHER_REPO = "davecthomas/ai-api-unified"


@pytest.fixture(autouse=True)
def budgets_stop(monkeypatch):
    monkeypatch.setattr(config_store, "budget_policy", lambda fresh=False: "block")


@pytest.fixture
def parts():
    return Events(), FakeTracker(), FakeTasks()


@pytest.fixture
def api(parts):
    events, tracker, tasks = parts
    app = create_app(
        events,
        tracker,
        tasks,
        operator_keys={"op-key": "dave"},
        service_keys={"svc": "console"},
        sweep_seconds=0,
        titler=_no_title,
    )
    with TestClient(app) as client:
        yield client
    work.Work.from_request(None).begin()


def _as(user: str) -> dict:
    """The headers the edge sends for a signed-in console user."""
    return {"Authorization": "Bearer svc", "X-MH-Actor": user}


def _watching(api, label: str, headers: dict = OPERATOR, watched: list[str] | None = None, **fields):
    body = {
        "statement": watch.statement(label),
        "label": label,
        "max_usd": "20",
        "watch": {"repos": watched or []},
        **fields,
    }
    return api.post("/v1/goals", json=body, headers=headers)


def _made(api, label: str, **fields) -> dict:
    """A watching goal, once the look it starts with has ended."""
    before = looks()
    made = _watching(api, label, **fields)
    assert made.status_code == 201, made.text
    look_ended(before)
    return made.json()


def _sweep(api, goal: dict) -> dict:
    swept = api.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    assert swept.status_code == 200, swept.text
    return swept.json()


def test_a_watching_goal_starts_active_with_an_empty_plan_its_starter_approved(api, parts, real_plans):
    events, _, tasks = parts
    label = _label()

    goal = _made(api, label)

    assert goal["status"] == "active" and goal["started_at"]
    assert goal["repos"] == [], "a watching goal may name no repo"
    assert goal["title"] == f"Issues labeled {label}"
    assert goal["statement"] == f"Fix each open issue labeled {label} as it appears."
    assert goal["watch"]["repos"] == [] and goal["watch"]["since"] and goal["watch"]["stopped_at"] is None
    assert goal["plan_approved_at"]
    with db.connect(autocommit=True) as conn:
        plan = plans.latest(conn, goal["id"])
    assert plan["drafts"] == [] and plan["created_by"] == "dave" and plan["source"] == plans.WATCHING
    assert tasks.tasks == {}, "no planning run starts until an issue comes"
    assert ("plan_approved", {"goal_id": goal["id"], "version": plan["version"], "issues": []}) in events.events
    moves = [
        p["changes"]["status"]
        for t, p in events.events
        if t == "goal_changed" and p["goal_id"] == goal["id"] and "status" in p["changes"]
    ]
    assert moves == [{"from": "planning", "to": "active"}]
    assert _sweep(api, goal)["met"] is False


def test_an_empty_plan_is_still_refused_for_any_other_goal():
    assert plans.problems([], [REPO]) == [([], "the plan has no drafts", "The plan has no tasks.")]


def test_a_watching_goal_saved_without_starting_is_active_once_resumed(api, real_plans):
    goal = _made(api, _label(), start=False)
    assert goal["status"] == "paused" and goal["plan_approved_at"]
    resumed = api.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR)
    assert resumed.status_code == 200 and resumed.json()["status"] == "active"


def test_a_watching_goal_with_no_issue_and_no_plan_is_not_sent_back_to_not_started(api, parts, real_plans):
    """plan_one leaves it as it is: the label watch brings its issues, and no planning run spends on none."""
    _, _, tasks = parts
    goal = _made(api, _label(), start=False)
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.plan WHERE goal_id = %s", (goal["id"],))
        conn.execute("UPDATE planner.goal SET plan_approved_at = NULL WHERE id = %s", (goal["id"],))

    resumed = api.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR)

    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["status"] == "planning"
    assert tasks.tasks == {}


def test_a_watching_goal_needs_a_label_a_budget_and_budgets_that_stop(api, monkeypatch):
    no_label = api.post(
        "/v1/goals", json={"statement": "Watch.", "max_usd": "20", "watch": {"repos": []}}, headers=OPERATOR
    )
    assert no_label.status_code == 422 and no_label.json()["detail"] == watch.NEEDS_LABEL

    no_budget = _watching(api, _label(), max_usd=None)
    assert no_budget.status_code == 422 and no_budget.json()["detail"] == watch.NO_BUDGET

    planned = _watching(api, _label(), stops_after="plan")
    assert planned.status_code == 422 and planned.json()["detail"] == watch.PLANS_EACH

    monkeypatch.setattr(config_store, "budget_policy", lambda fresh=False: "track")
    tracked = _watching(api, _label())
    assert tracked.status_code == 409 and tracked.json()["detail"] == watch.TRACKED


def test_a_label_another_open_goal_watches_in_the_same_place_is_refused(api):
    label = _label()
    first = _made(api, label, watched=[REPO])

    again = _watching(api, label)
    assert again.status_code == 409
    assert again.json()["detail"] == watch.YOURS.format(title=first["title"], label=label, place=REPO)
    assert _watching(api, label.upper(), watched=[REPO]).status_code == 409, "a label is matched in any case"

    elsewhere = _watching(api, label, watched=[OTHER_REPO])
    assert elsewhere.status_code == 201, "a repo the two do not share"
    assert _watching(api, _label()).status_code == 201, "another label"


def test_the_refusal_names_the_other_goal_only_to_its_owner(api):
    ana, bo, label = f"ana-{uuid.uuid4().hex[:6]}@example.com", f"bo-{uuid.uuid4().hex[:6]}@example.com", _label()
    first = _made(api, label, headers=_as(ana))

    theirs = _watching(api, label, headers=_as(bo))
    assert theirs.status_code == 409
    assert theirs.json()["detail"] == watch.OTHERS.format(label=label, place="GitHub")
    assert first["id"] not in theirs.json()["detail"] and first["title"] not in theirs.json()["detail"]

    mine = _watching(api, label, headers=_as(ana))
    assert mine.status_code == 409
    assert mine.json()["detail"] == watch.YOURS.format(title=first["title"], label=label, place="GitHub")


def test_the_refusal_never_names_a_repo_only_another_persons_watch_names(api):
    """The row rules hide another person's goal, and the repos its watch is limited to with it: a repo Bo did not
    name could be a private one of Ana's."""
    ana, bo, label = f"ana-{uuid.uuid4().hex[:6]}@example.com", f"bo-{uuid.uuid4().hex[:6]}@example.com", _label()
    _made(api, label, headers=_as(ana), watched=[REPO])

    theirs = _watching(api, label, headers=_as(bo))
    assert theirs.status_code == 409
    assert theirs.json()["detail"] == watch.OTHERS.format(label=label, place="GitHub")
    assert REPO not in theirs.json()["detail"]

    named = _watching(api, label, headers=_as(bo), watched=[REPO])
    assert named.status_code == 409, "a repo Bo named himself"
    assert named.json()["detail"] == watch.OTHERS.format(label=label, place=REPO)


def _looks_together(monkeypatch) -> None:
    """Holds each look for another watching goal until two have looked, or two seconds have passed: two requests
    that can both look before either saves then both do, as a race would have them."""
    read = store.watching_goals
    looked: list[bool] = []
    both = threading.Condition()

    def held(conn):
        found = read(conn)
        with both:
            looked.append(True)
            both.notify_all()
            both.wait_for(lambda: len(looked) >= 2, timeout=2)
        return found

    monkeypatch.setattr(store, "watching_goals", held)


def _watches_on(label: str) -> int:
    with db.connect(autocommit=True) as conn:
        found = conn.execute(
            "SELECT count(*) FROM planner.goal WHERE lower(label) = lower(%s) AND watch IS NOT NULL "
            "AND (watch->>'stopped_at') IS NULL",
            (label,),
        ).fetchone()
    return found[0]


def test_two_goals_made_at_once_to_watch_one_label_in_one_place_save_one(api, monkeypatch):
    label = _label()
    _looks_together(monkeypatch)
    before = looks()

    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(lambda _: _watching(api, label), range(2)))

    assert sorted(a.status_code for a in answers) == [201, 409], [a.text for a in answers]
    look_ended(before)
    assert _watches_on(label) == 1


def test_two_watches_turned_on_at_once_for_one_label_in_one_place_save_one(api, monkeypatch):
    label = _label()
    goals = []
    for _ in range(2):
        goal = _made(api, label)
        off = api.post(f"/v1/goals/{goal['id']}/watch", json={"on": False}, headers=OPERATOR)
        assert off.status_code == 200, off.text
        goals.append(goal)
    _looks_together(monkeypatch)
    before = looks()

    def on(goal: dict):
        return api.post(f"/v1/goals/{goal['id']}/watch", json={"on": True}, headers=OPERATOR)

    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(on, goals))

    assert sorted(a.status_code for a in answers) == [200, 409], [a.text for a in answers]
    look_ended(before)
    assert _watches_on(label) == 1


def _lock_waiters() -> int:
    """How many connections to this test's database wait for an advisory lock."""
    with db.connect(autocommit=True) as conn:
        found = conn.execute(
            "SELECT count(*) FROM pg_locks l JOIN pg_database d ON d.oid = l.database "
            "WHERE l.locktype = 'advisory' AND NOT l.granted AND d.datname = current_database()"
        ).fetchone()
    return found[0]


def test_a_goal_whose_save_waits_on_its_labels_lock_holds_up_no_other_request(api):
    """Another save holds the label: the new watching goal's save waits for it off the event loop, so the
    planner answers every other request meanwhile. It once waited on the loop, and every page waited with it."""
    label = _label()
    before = looks()
    with ThreadPoolExecutor(2) as pool, db.connect() as holder:
        try:
            # As a save of a watch takes it (watch.refuse_taken), until its transaction ends.
            holder.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"watch:{label}",))
            made = pool.submit(_watching, api, label)
            deadline = time.monotonic() + 10
            while not _lock_waiters():
                assert time.monotonic() < deadline, "the create never waited on the label's lock"
                time.sleep(0.01)
            listed = pool.submit(api.get, "/v1/goals", headers=OPERATOR)
            try:
                answered = listed.result(timeout=5)
            except TimeoutError:
                answered = None
        finally:
            holder.rollback()

    assert answered is not None, "the planner answered nothing while a create waited on its label's lock"
    assert answered.status_code == 200, answered.text
    assert made.result().status_code == 201, made.result().text
    look_ended(before)
    assert _watches_on(label) == 1


def test_a_goal_reopened_while_its_watch_is_on_is_refused_when_another_goal_watches_its_label(api):
    """Canceling a goal leaves its watch on, so reopening it turns the watch on again: the same look as Watch."""
    label = _label()
    first = _made(api, label)
    assert api.post(f"/v1/goals/{first['id']}/cancel", headers=OPERATOR).status_code == 200
    second = _made(api, label)

    reopened = api.post(f"/v1/goals/{first['id']}/reopen", headers=OPERATOR)
    assert reopened.status_code == 409
    assert reopened.json()["detail"] == watch.YOURS.format(title=second["title"], label=label, place="GitHub")
    assert api.get(f"/v1/goals/{first['id']}", headers=OPERATOR).json()["status"] == "canceled"

    api.post(f"/v1/goals/{second['id']}/cancel", headers=OPERATOR)
    assert api.post(f"/v1/goals/{first['id']}/reopen", headers=OPERATOR).status_code == 200


def test_a_watching_goal_given_a_label_another_goal_watches_is_refused(api):
    label = _label()
    first = _made(api, label)
    second = _made(api, _label())

    moved = api.patch(f"/v1/goals/{second['id']}", json={"label": label.upper()}, headers=OPERATOR)
    assert moved.status_code == 409
    assert moved.json()["detail"] == watch.YOURS.format(title=first["title"], label=label.upper(), place="GitHub")
    assert api.get(f"/v1/goals/{second['id']}", headers=OPERATOR).json()["label"] == second["label"]


def test_where_two_watches_meet():
    def goal(tracker=None, project=None, repos=()):
        return {"tracker": tracker, "tracker_settings": {"project": project}, "watch": {"repos": list(repos)}}

    for yours in (True, False):
        assert watch.place(goal("jira", "VL"), goal("jira", "vl"), yours=yours) == "the Jira project VL"
        assert watch.place(goal("jira", "VL"), goal("jira", "OPS"), yours=yours) is None
        assert watch.place(goal("jira", "VL"), goal("github"), yours=yours) is None, "another tracker"
        assert watch.place(goal(repos=["o/a", "o/b"]), goal(repos=["O/B", "o/c"]), yours=yours) == "o/b"
        assert watch.place(goal(repos=["o/a"]), goal(repos=["o/c"]), yours=yours) is None
        assert watch.place(goal(repos=["o/a"]), goal(), yours=yours) == "o/a", "a watch with no limit covers all"
        assert watch.place(goal(), goal(), yours=yours) == "GitHub"
    assert watch.place(goal(), goal(repos=["o/b", "o/a"]), yours=True) == "o/a, o/b", "the owner's own repos"
    assert watch.place(goal(), goal(repos=["o/b", "o/a"]), yours=False) == "GitHub", "never another person's"


def test_a_watching_goal_stays_active_while_it_watches_and_once_stopped_ends_with_its_work(api, parts, monkeypatch):
    events, tracker, tasks = parts
    # Each issue the watch adds is planned before it runs: that is part 2 of the spec. Here every one is covered.
    monkeypatch.setattr(store, "plan_covers", lambda conn, goal_id, ref: True)
    label = _label()
    goal = _made(api, label, repos=[REPO])
    ref = tracker.add(REPO, _number(), labels=[label])
    assert ref in _sweep(api, goal)["joined"], "Check for new issues now reads the label first, by a look"
    [task] = [t for t in tasks.tasks.values() if t["external_ref"] == ref]
    tracker.issues[ref].state = "closed"
    task["status"] = "closed"

    assert _sweep(api, goal)["met"] is False, "every issue closed, and it still watches"
    assert api.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "active"

    stopped = api.post(f"/v1/goals/{goal['id']}/watch", json={"on": False}, headers=OPERATOR)
    assert stopped.status_code == 200 and stopped.json()["watch"]["stopped_at"]
    assert ("goal_watch_set", {"goal_id": goal["id"], "on": False, "by": "dave"}) in events.events
    later = tracker.add(REPO, _number(), labels=[label])

    swept = _sweep(api, goal)
    assert swept["met"] is True and later not in swept["joined"], "met once its work ends; no later issue"
    assert not any(t["external_ref"] == later for t in tasks.tasks.values())


def test_the_sweep_of_a_watching_goal_reads_no_label(api, parts):
    _, tracker, _ = parts
    label = _label()
    goal = _made(api, label, repos=[REPO])
    unadded = tracker.add(REPO, _number(), labels=[label])

    async def sweep():
        with work.Work.for_goal(goal).run():
            return await api.app.state.label_watch.sweep_one(goal)

    assert unadded not in asyncio.run(sweep()).joined, "the sweep reads no label: the watch adds its issues"


def test_a_watch_stopped_before_any_issue_came_is_met_once_no_task_has_work_left(api, parts):
    events, tracker, tasks = parts
    label = _label()
    goal = _made(api, label, repos=[REPO])
    assert _sweep(api, goal)["met"] is False, "it waits for its issues while it watches"

    api.post(f"/v1/goals/{goal['id']}/watch", json={"on": False}, headers=OPERATOR)
    later = tracker.add(REPO, _number(), labels=[label])
    tasks.create(goal_id=goal["id"], external_ref=f"{goal['id']}:left", title="left")
    assert _sweep(api, goal)["met"] is False, "a task with work left keeps it open"

    for task in tasks.tasks.values():
        task["status"] = "closed"
    swept = _sweep(api, goal)
    assert swept["met"] is True and later not in swept["joined"]
    met = [p for t, p in events.events if t == "goal_met" and p["goal_id"] == goal["id"]]
    assert met == [{"goal_id": goal["id"], "reason": "it stopped watching its label before any issue came"}]


def test_a_goal_that_does_not_watch_still_waits_for_its_first_issue(api, parts):
    goal = api.post("/v1/goals", json={"statement": "Fix.", "repos": [REPO], "label": _label()}, headers=OPERATOR)
    assert _sweep(api, goal.json())["met"] is False


def test_a_watching_goal_refuses_words_other_than_its_own(api):
    label = _label()
    wanted = watch.OWN_WORDS.format(title=watch.title(label), statement=watch.statement(label))

    statement = _watching(api, label, statement="Fix the login bugs.")
    assert statement.status_code == 422 and statement.json()["detail"] == wanted
    title = _watching(api, label, title="Login bugs")
    assert title.status_code == 422 and title.json()["detail"] == wanted
    with db.connect(autocommit=True) as conn:
        assert conn.execute("SELECT 1 FROM planner.goal WHERE label = %s", (label,)).fetchone() is None

    same = _made(api, label, title=watch.title(label))
    assert same["title"] == watch.title(label) and same["statement"] == watch.statement(label)


def test_a_watch_turns_on_again_only_while_the_goal_is_open_and_its_label_is_free(api, parts):
    events, _, _ = parts
    label = _label()
    goal = _made(api, label)
    off = api.post(f"/v1/goals/{goal['id']}/watch", json={"on": False}, headers=OPERATOR).json()
    again = api.post(f"/v1/goals/{goal['id']}/watch", json={"on": False}, headers=OPERATOR).json()
    assert again["watch"]["stopped_at"] == off["watch"]["stopped_at"], "stopping twice changes nothing"
    assert [p for t, p in events.events if t == "goal_watch_set"] == [
        {"goal_id": goal["id"], "on": False, "by": "dave"}
    ]

    other = _made(api, label)
    taken = api.post(f"/v1/goals/{goal['id']}/watch", json={"on": True}, headers=OPERATOR)
    assert taken.status_code == 409
    assert taken.json()["detail"] == watch.YOURS.format(title=other["title"], label=label, place="GitHub")
    api.post(f"/v1/goals/{other['id']}/cancel", headers=OPERATOR)

    on = api.post(f"/v1/goals/{goal['id']}/watch", json={"on": True}, headers=OPERATOR)
    assert on.status_code == 200 and on.json()["watch"]["stopped_at"] is None
    assert ("goal_watch_set", {"goal_id": goal["id"], "on": True, "by": "dave"}) in events.events

    api.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR)
    api.post(f"/v1/goals/{goal['id']}/watch", json={"on": False}, headers=OPERATOR)
    ended = api.post(f"/v1/goals/{goal['id']}/watch", json={"on": True}, headers=OPERATOR)
    assert ended.status_code == 409 and ended.json()["detail"] == watch.ENDED

    plain = api.post(
        "/v1/goals", json={"statement": "Fix.", "repos": [REPO], "label": _label()}, headers=OPERATOR
    ).json()
    refused = api.post(f"/v1/goals/{plain['id']}/watch", json={"on": False}, headers=OPERATOR)
    assert refused.status_code == 422 and refused.json()["detail"] == watch.NOT_WATCHING


def test_a_goals_read_says_when_it_last_took_issues_in_and_which(api, parts):
    events, _, _ = parts
    goal = _made(api, _label())
    assert api.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["watch"]["last"] is None

    now = datetime.now(UTC)
    tags = {"goal_id": goal["id"]}

    def taken(ref: str, at: datetime, actor: str = "planner") -> None:
        events.emit("issue_added", {"ref": ref}, actor=actor, tags=tags, time_utc=at.isoformat())

    taken("github:o/r#1", now - timedelta(hours=2))
    taken("github:o/r#2", now - timedelta(minutes=1))
    taken("github:o/r#3", now)
    taken("github:o/r#4", now, actor="dave")

    last = api.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["watch"]["last"]
    assert last == {"at": now.isoformat(), "refs": ["github:o/r#2", "github:o/r#3"]}

    plain = api.post("/v1/goals", json={"statement": "Fix.", "repos": [REPO], "label": _label()}, headers=OPERATOR)
    assert api.get(f"/v1/goals/{plain.json()['id']}", headers=OPERATOR).json()["watch"] is None


def test_a_failed_read_of_what_a_goal_took_in_is_said_and_the_held_count_is_given():
    def broken(*args, **kwargs):
        raise RuntimeError("down")

    goal = {"id": "g-1", "watch": {"repos": [], "since": "x", "stopped_at": None}}
    served = watch.served(goal, broken, 3)
    assert served["last"] is None and served["unread"] is True and served["held"] == 3


def test_goal_watch_set_is_a_registered_schema():
    schemas = json.loads((REPO_ROOT / "tests" / "events" / "registered_schemas.json").read_text())
    assert schemas["goal_watch_set v1"]["required"] == ["goal_id", "on", "by"]


def test_the_look_for_another_goal_reads_every_goal(api):
    """The row rules hide another person's goal from the person who asks: the look reads as the deployment."""
    ana, label = f"ana-{uuid.uuid4().hex[:6]}@example.com", _label()
    _made(api, label, headers=_as(ana))
    with db.session(work.Work.for_deployment("a test"), autocommit=True) as conn:
        assert any(g["label"] == label for g in store.watching_goals(conn))
    bo = {"label": label, "tracker": None, "watch": {"repos": []}}
    with work.Work.as_user("bo@example.com", False).run():
        # Bo's own connection, which the row rules hold to his goals: the look reads on one of its own.
        with db.session(autocommit=True) as conn, conn.transaction(), pytest.raises(Exception, match="already"):
            watch.refuse_taken(conn, bo, "bo@example.com")
        with db.session(autocommit=True) as conn, pytest.raises(errors.Fault):
            watch.refuse_taken(conn, bo, "bo@example.com")
