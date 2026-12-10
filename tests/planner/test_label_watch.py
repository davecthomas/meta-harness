# Created by the meta-harness in run t-343872899a1c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The label watch (docs/specs/watch-a-label.md, part 2; planner/label_watch.py)."""

import dataclasses
import logging

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, fallback, passes, work
from meta_harness.config import store as config_store
from meta_harness.planner import label_watch, reach, repo_pick, store, watch
from meta_harness.planner.service import create_app
from meta_harness.planner.tracker import Issue
from meta_harness.trackers.base import TrackerError

from .test_planner import OPERATOR, REPO, Events, FakeTasks, FakeTracker, _label, _no_title, _number, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db
OTHER = "davecthomas/ai-api-unified"
THIRD = "davecthomas/third"


class Tracker(FakeTracker):
    """A tracker that lists by label, as the label watch reads it, and can fail."""

    def __init__(self):
        super().__init__()
        self.unreadable = False
        self.reads: list[str] = []

    async def list_labeled(self, label, repos):
        self.reads.append(label)
        if self.unreadable:
            raise TrackerError("the tracker did not answer", retryable=False)
        limit = {r.lower() for r in repos}
        return [
            i
            for i in self.issues.values()
            if i.state == "open" and label in i.labels and (not limit or not i.repo or i.repo.lower() in limit)
        ]

    def jira(self, key, label, body="", title="Fix it", labels=()):
        """A Jira-style issue: its repo is not the tracker's to say."""
        ref = f"jira:{key}"
        self.issues[ref] = Issue(
            ref=ref, repo="", number=_number(), title=title, body=body, labels=[label, *labels], state="open"
        )
        return ref


class Tasks(FakeTasks):
    def reopen(self, task_id, task):
        self.reopened = [*getattr(self, "reopened", []), (task_id, task["external_ref"])]
        self.tasks[task_id]["status"] = "queued"
        return self.tasks[task_id]


@pytest.fixture(autouse=True)
def budgets_stop(monkeypatch):
    monkeypatch.setattr(config_store, "budget_policy", lambda fresh=False: "block")


@pytest.fixture(autouse=True)
def plans_cover(monkeypatch):
    """A plan decided on every issue, unless a test says otherwise."""
    monkeypatch.setattr(store, "plan_covers", lambda conn, goal_id, ref, seen=frozenset(): True)


@pytest.fixture
def parts():
    return Events(), Tracker(), Tasks()


@pytest.fixture
def app(parts):
    events, tracker, tasks = parts
    made = create_app(
        events,
        tracker,
        tasks,
        operator_keys={"op-key": "dave"},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
    )
    with TestClient(made):
        yield made
    work.Work.from_request(None).begin()


@pytest.fixture
def api(app):
    with TestClient(app) as client:
        yield client


@pytest.fixture
def swept(app, monkeypatch):
    """The goals the watch swept at once; a sweep itself is not what these tests look at."""
    seen: list[str] = []

    async def sweep_one(goal):
        seen.append(goal["id"])
        return type("Result", (), {"errors": []})()

    monkeypatch.setattr(app.state, "label_watch", dataclasses.replace(app.state.label_watch, sweep_one=sweep_one))
    return seen


def _made(api, label, **fields):
    body = {"statement": watch.statement(label), "label": label, "max_usd": "20", "watch": {"repos": []}, **fields}
    made = api.post("/v1/goals", json=body, headers=OPERATOR)
    assert made.status_code == 201, made.text
    return made.json()


def _link(ref):
    with db.session(autocommit=True) as conn:
        return store.link(conn, ref)


def _goal(goal_id):
    with db.session(autocommit=True) as conn:
        return store.get(conn, goal_id)


def _turn(app):
    import asyncio

    asyncio.run(label_watch.turn(app.state.label_watch))


def _added(events, ref):
    return [p for t, p in events.events if t == "issue_added" and p.get("ref") == ref]


def _owner_can_push_to(monkeypatch, *names):
    async def offered(identity, transport=None):
        return {"repos": [{"name": n, "access": "write"} for n in names] + [{"name": "someone/else", "access": "read"}]}

    monkeypatch.setattr(reach, "offered", offered)


def _picks(monkeypatch, found):
    calls = []

    async def pick(goal, spec_text=None, request=None):
        calls.append((goal["title"], goal["statement"]))
        return found

    monkeypatch.setattr(repo_pick, "pick", pick)
    return calls


def test_a_labeled_issue_joins_its_goal_once(api, app, parts, swept):
    events, tracker, _ = parts
    label = _label()
    goal = _made(api, label, repos=[REPO])
    ref = tracker.add(REPO, _number(), labels=[label])

    _turn(app)
    _turn(app)

    assert _link(ref)["goal_id"] == goal["id"]
    with db.session(autocommit=True) as conn:
        picked = conn.execute("SELECT picked FROM planner.issue_link WHERE ref = %s", (ref,)).fetchone()[0]
    assert picked is False, "no operator read it, so the sweep's outside-author hold still applies"
    assert len(_added(events, ref)) == 1 and _added(events, ref)[0]["goal_id"] == goal["id"]
    assert swept == [goal["id"]], "swept at once, and not again when nothing came"


def test_an_issue_another_open_goal_holds_or_a_person_removed_stays_where_it_is(api, app, parts, swept):
    events, tracker, _ = parts
    label, other = _label(), _label()
    mine, theirs = _made(api, label, repos=[REPO]), _made(api, other, repos=[REPO])
    held = tracker.add(REPO, _number(), labels=[label])
    removed = tracker.add(REPO, _number(), labels=[label])
    with db.session(autocommit=True) as conn:
        store.add_refs(conn, theirs["id"], [(held, REPO)])
        store.add_refs(conn, mine["id"], [(removed, REPO)])
        store.drop_ref(conn, mine["id"], removed)

    _turn(app)

    assert _link(held)["goal_id"] == theirs["id"] and _added(events, held) == []
    assert _link(removed)["dropped"] is True and _added(events, removed) == []
    assert swept == []


def test_an_issue_a_plan_left_out_stays_out_while_it_is_open_and_labeled(api, app, parts, swept):
    events, tracker, _ = parts
    label = _label()
    goal = _made(api, label, repos=[REPO])
    ref = tracker.add(REPO, _number(), labels=[label])
    _turn(app)
    with db.session(autocommit=True) as conn:
        assert store.plan_leave_out(conn, goal["id"], ref, REPO)

    _turn(app)

    link = _link(ref)
    assert link["dropped"] is True and link["planned_at"], "the plan's decision stands"
    assert len(_added(events, ref)) == 1


def test_an_issue_with_two_watched_labels_goes_to_the_goal_that_watched_longer(api, app, parts, swept):
    _, tracker, _ = parts
    first, second = _label(), _label()
    older = _made(api, first, repos=[REPO])
    _made(api, second, repos=[REPO])
    ref = tracker.add(REPO, _number(), labels=[second, first])

    _turn(app)

    assert _link(ref)["goal_id"] == older["id"]


def test_an_issue_of_an_ended_goal_joins_this_one(api, app, parts, swept):
    _, tracker, _ = parts
    label = _label()
    goal = _made(api, label, repos=[REPO])
    ref = tracker.add(REPO, _number(), labels=[label])
    ended = _made(api, _label(), repos=[REPO])
    with db.session(autocommit=True) as conn:
        store.add_refs(conn, ended["id"], [(ref, REPO)])
        conn.execute("UPDATE planner.goal SET status = 'canceled' WHERE id = %s", (ended["id"],))

    _turn(app)

    assert _link(ref)["goal_id"] == goal["id"]


def test_a_paused_goal_takes_nothing_until_it_resumes(api, app, parts, swept):
    _, tracker, _ = parts
    label = _label()
    goal = _made(api, label, repos=[REPO])
    ref = tracker.add(REPO, _number(), labels=[label])
    assert api.post(f"/v1/goals/{goal['id']}/pause", headers=OPERATOR).status_code == 200

    _turn(app)
    assert _link(ref) is None and label not in tracker.reads
    assert api.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR).status_code == 200
    _turn(app)

    assert _link(ref)["goal_id"] == goal["id"]


def test_a_jira_issue_that_names_a_repo_gets_it_and_a_new_repo_joins_the_goal(api, app, parts, swept, monkeypatch):
    events, tracker, _ = parts
    _owner_can_push_to(monkeypatch, REPO, OTHER)
    label = _label()
    goal = _made(api, label, repos=[REPO])
    by_line = tracker.jira(f"WATCH-{_number()}", label, body=f"Fix it.\n\nRepo: {OTHER}\n")
    by_label = tracker.jira(f"WATCH-{_number()}", label, labels=["repo:ai-api-unified"])

    _turn(app)

    assert _link(by_line)["repo"] == OTHER and _link(by_label)["repo"] == OTHER
    assert _goal(goal["id"])["repos"] == [REPO, OTHER]
    changes = [
        p for t, p in events.events if t == "goal_changed" and p["goal_id"] == goal["id"] and "repos" in p["changes"]
    ]
    assert len(changes) == 1


def test_a_jira_issue_that_names_none_gets_the_picked_repo_and_its_reason(api, app, parts, swept, monkeypatch):
    _, tracker, _ = parts
    _owner_can_push_to(monkeypatch, REPO, OTHER)
    calls = _picks(monkeypatch, {OTHER: "it changes the client"})
    label = _label()
    goal = _made(api, label, watch={"repos": []})
    ref = tracker.jira(f"WATCH-{_number()}", label, title="Client times out", body="Fix the client.")

    _turn(app)

    link = _link(ref)
    assert (link["repo"], link["repo_reason"], link["held_kind"]) == (OTHER, "it changes the client", None)
    assert calls == [("Client times out", "Fix the client.")]
    assert _goal(goal["id"])["repos"] == [OTHER]


def test_a_jira_issue_with_no_pick_or_a_repo_its_owner_cannot_push_to_is_held_as_no_repo(
    api, app, parts, swept, monkeypatch
):
    _, tracker, _ = parts
    _owner_can_push_to(monkeypatch, REPO)
    _picks(monkeypatch, {})
    label = _label()
    goal = _made(api, label, repos=[REPO])
    nothing = tracker.jira(f"WATCH-{_number()}", label)
    forbidden = tracker.jira(f"WATCH-{_number()}", label, body="Repo: someone/else\n")

    _turn(app)

    assert _link(nothing)["held_kind"] == "no_repo" and "picked" in _link(nothing)["held_reason"]
    assert _link(forbidden)["held_kind"] == "no_repo" and "someone/else" in _link(forbidden)["held_reason"]
    assert "cannot push" in _link(forbidden)["held_reason"]
    assert _goal(goal["id"])["repos"] == [REPO], "a held issue adds no repo"


def test_an_own_tracker_issue_in_a_repo_the_owner_cannot_push_to_is_left_alone(api, app, parts, swept, monkeypatch):
    events, tracker, _ = parts
    _owner_can_push_to(monkeypatch, REPO)
    label = _label()
    goal = _made(api, label, repos=[REPO])
    ref = f"mh:{_number()}"
    tracker.issues[ref] = Issue(
        ref=ref, repo=THIRD, number=_number(), title="Theirs", body="", labels=[label], state="open"
    )
    mine = f"mh:{_number()}"
    tracker.issues[mine] = Issue(
        ref=mine, repo=REPO, number=_number(), title="Mine", body="", labels=[label], state="open"
    )

    _turn(app)

    assert _link(ref) is None and _added(events, ref) == []
    assert _link(mine)["goal_id"] == goal["id"]
    assert _goal(goal["id"])["repos"] == [REPO]


def test_an_issue_outside_the_goals_limit_is_left_alone(api, app, parts, swept, monkeypatch):
    events, tracker, _ = parts
    _owner_can_push_to(monkeypatch, REPO, OTHER, THIRD)
    label = _label()
    goal = _made(api, label, repos=[REPO], watch={"repos": [REPO]})
    named = tracker.jira(f"WATCH-{_number()}", label, body=f"Repo: {THIRD}\n")
    in_github = tracker.add(THIRD, _number(), labels=[label])
    inside = tracker.add(REPO, _number(), labels=[label])
    tracker.issues[in_github].repo = THIRD

    _turn(app)

    assert _link(named) is None and _link(in_github) is None and _added(events, named) == []
    assert _link(inside)["goal_id"] == goal["id"]
    assert _goal(goal["id"])["repos"] == [REPO]


def test_a_reopened_issue_is_planned_again_and_once_kept_its_closed_task_is_reopened(api, app, parts, monkeypatch):
    events, tracker, tasks = parts
    label = _label()
    goal = _made(api, label, repos=[REPO])
    ref = tracker.add(REPO, _number(), labels=[label])
    _turn(app)
    assert [t["external_ref"] for t in tasks.tasks.values()] == [ref], "swept at once, it became a task"
    [task] = [t for t in tasks.tasks.values() if t["external_ref"] == ref]
    task["status"] = "closed"
    tracker.issues[ref].state = "closed"
    api.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    assert _link(ref)["state"] == "closed"

    tracker.issues[ref].state = "open"
    monkeypatch.setattr(store, "plan_covers", lambda conn, goal_id, ref, seen=frozenset(): False)
    _turn(app)

    link = _link(ref)
    assert (link["state"], link["task_id"], link["planned_at"]) == ("open", None, None)
    assert link["held_kind"] == "after_plan" and not hasattr(tasks, "reopened")
    assert len(_added(events, ref)) == 1, "it is not added again"

    monkeypatch.setattr(store, "plan_covers", lambda conn, goal_id, ref, seen=frozenset(): True)
    swept = api.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)

    assert swept.json()["errors"] == [], swept.text
    assert tasks.reopened == [(task["id"], ref)]
    assert _link(ref)["task_id"] == task["id"] and task["status"] == "queued"


def test_an_unreadable_tracker_leaves_the_goal_as_it_was_and_is_read_again(api, app, parts, swept):
    _, tracker, _ = parts
    label = _label()
    goal = _made(api, label, repos=[REPO])
    ref = tracker.add(REPO, _number(), labels=[label])
    tracker.unreadable = True

    _turn(app)

    assert _link(ref) is None and _goal(goal["id"])["repos"] == [REPO] and swept == []
    [problem] = app.state.sweeps[goal["id"]]["errors"]
    assert label in problem and "did not answer" in problem
    tracker.unreadable = False
    _turn(app)
    assert _link(ref)["goal_id"] == goal["id"] and tracker.reads.count(label) == 2


def test_one_goals_failure_does_not_stop_the_next(api, app, parts, swept, monkeypatch):
    _, tracker, _ = parts
    first, second = _label(), _label()
    _made(api, first, repos=[REPO])
    _made(api, second, repos=[REPO])
    ref = tracker.add(REPO, _number(), labels=[second])
    real = tracker.list_labeled

    async def broken(label, repos):
        if label == first:
            raise RuntimeError("a defect")
        return await real(label, repos)

    monkeypatch.setattr(tracker, "list_labeled", broken)

    _turn(app)

    assert _link(ref) is not None


def test_it_runs_every_300_seconds_and_a_bad_setting_falls_back_naming_it(monkeypatch, caplog):
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.delenv("MH_LABEL_WATCH_SECONDS", raising=False)
    assert label_watch.every_seconds() == 300 and fallback.DEFAULTED == {}
    monkeypatch.setenv("MH_LABEL_WATCH_SECONDS", "60")
    assert label_watch.every_seconds() == 60
    monkeypatch.setenv("MH_LABEL_WATCH_SECONDS", "soon")
    with caplog.at_level(logging.ERROR, logger="meta_harness.settings"):
        assert label_watch.every_seconds() == 300
    assert "MH_LABEL_WATCH_SECONDS" in caplog.text and "MH_LABEL_WATCH_SECONDS" in fallback.DEFAULTED


def test_the_planner_starts_the_pass_every_300_seconds(parts, monkeypatch):
    started = []
    monkeypatch.setattr(passes, "every", lambda name, seconds, turn: started.append((name, seconds)))
    monkeypatch.delenv("MH_LABEL_WATCH_SECONDS", raising=False)
    events, tracker, tasks = parts
    app = create_app(
        events, tracker, tasks, operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=1, titler=_no_title
    )
    with TestClient(app):
        pass
    assert ("label watch", 300.0) in started
