# Created by the meta-harness in run t-343872899a1c:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The label watch (docs/technical-design.md, "The label watch"; planner/label_watch.py)."""

import dataclasses
import logging

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, fallback, passes, work
from meta_harness.config import store as config_store
from meta_harness.planner import label_watch, reach, repo_pick, store, watch
from meta_harness.planner.service import create_app
from meta_harness.planner.sweep import SweepResult, is_swept
from meta_harness.planner.tracker import Issue
from meta_harness.trackers import jira
from meta_harness.trackers.base import TrackerError

from .test_planner import OPERATOR, REPO, Events, FakeTasks, FakeTracker, _label, _no_title, _number  # noqa: F401
from .test_planner import look_ended, looks, migrated, registry  # noqa: F401

import advanced_values

pytestmark = pytest.mark.db
OTHER = "davecthomas/ai-api-unified"
THIRD = "davecthomas/third"


class Tracker(FakeTracker):
    """A tracker that lists by label, as the label watch reads it, and can fail."""

    def __init__(self):
        super().__init__()
        self.unreadable = False
        self.reads: list[str] = []
        # The goal's repos, when a Jira issue reads with the repo Jira's tracker gives it (jira.repo_for). None
        # reads it with no repo.
        self.goal_repos: tuple[str, ...] | None = None

    def _as_jira_reads(self, issue):
        if self.goal_repos is None or not issue.ref.startswith("jira:"):
            return issue
        return dataclasses.replace(issue, repo=jira.repo_for(self.goal_repos, issue.body, issue.labels))

    async def list_labeled(self, label, repos):
        self.reads.append(label)
        if self.unreadable:
            raise TrackerError("the tracker did not answer", retryable=False)
        return [self._as_jira_reads(issue) for issue in await super().list_labeled(label, repos)]

    async def read(self, ref):
        return self._as_jira_reads(await super().read(ref))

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
    """A watching goal, once the look it starts with has ended."""
    body = {"statement": watch.statement(label), "label": label, "max_usd": "20", "watch": {"repos": []}, **fields}
    before = looks()
    made = api.post("/v1/goals", json=body, headers=OPERATOR)
    assert made.status_code == 201, made.text
    look_ended(before)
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


def _places(monkeypatch, found):
    """The repo the model names for an issue, with its reason: (name, reason), or None for none of them."""
    calls = []

    async def place(goal, issue, repos):
        calls.append((issue.title, issue.body, [r["name"] for r in repos]))
        return found

    monkeypatch.setattr(repo_pick, "place", place)
    return calls


def _post(api, path, **body):
    answer = api.post(path, json=body or None, headers=OPERATOR)
    assert answer.status_code == 200, answer.text
    return answer.json()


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


def test_a_new_watching_goal_takes_in_the_issues_that_already_have_its_label(api, app, parts, swept):
    events, tracker, _ = parts
    label = _label()
    ref = tracker.add(REPO, _number(), labels=[label])

    goal = _made(api, label, repos=[REPO])

    assert _link(ref)["goal_id"] == goal["id"], "with no turn of the pass"
    assert len(_added(events, ref)) == 1 and swept == [goal["id"]]


def test_a_watch_may_leave_its_statement_out(api, app, parts, swept):
    """A connected app sends only the label: the planner writes the words New goal sends for it."""
    label = _label()
    body = {"label": label, "max_usd": "20", "watch": {"repos": []}}
    before = looks()
    made = api.post("/v1/goals", json=body, headers=OPERATOR)
    assert made.status_code == 201, made.text
    look_ended(before)
    assert (made.json()["statement"], made.json()["title"]) == (watch.statement(label), watch.title(label))
    # Words of the person's own are still refused, never dropped.
    other = api.post("/v1/goals", json={**body, "label": _label(), "statement": "Fix them all."}, headers=OPERATOR)
    assert other.status_code == 422 and "takes its words from the label" in other.text


def test_check_for_new_issues_now_reads_the_label_of_a_watching_goal(api, app, parts):
    _, tracker, _ = parts
    label = _label()
    goal = _made(api, label, repos=[REPO])
    ref = tracker.add(REPO, _number(), labels=[label])

    found = _post(api, f"/v1/goals/{goal['id']}/sweep")

    assert _link(ref)["goal_id"] == goal["id"] and found["errors"] == []
    tracker.unreadable = True
    again = _post(api, f"/v1/goals/{goal['id']}/sweep")
    [problem] = again["errors"]
    assert label in problem and "did not answer" in problem, "what the look could not read is in the answer"


def test_a_watch_turned_on_again_looks_at_once(api, app, parts, swept):
    _, tracker, _ = parts
    label = _label()
    goal = _made(api, label, repos=[REPO])
    _post(api, f"/v1/goals/{goal['id']}/watch", on=False)
    ref = tracker.add(REPO, _number(), labels=[label])
    _turn(app)
    assert _link(ref) is None

    before = looks()
    _post(api, f"/v1/goals/{goal['id']}/watch", on=True)
    look_ended(before)

    assert _link(ref)["goal_id"] == goal["id"]


def test_a_goal_is_looked_at_by_one_look_at_a_time(api, app, parts, swept):
    _, tracker, _ = parts
    label = _label()
    goal = _made(api, label, repos=[REPO])
    ref = tracker.add(REPO, _number(), labels=[label])
    reads = tracker.reads.count(label)
    app.state.label_watch.looking.add(goal["id"])

    _turn(app)
    assert _link(ref) is None and tracker.reads.count(label) == reads, "another look is at work on it"
    app.state.label_watch.looking.discard(goal["id"])
    _turn(app)

    assert _link(ref)["goal_id"] == goal["id"] and app.state.label_watch.looking == set()


def test_a_paused_goal_takes_nothing_and_looks_at_once_when_it_resumes(api, app, parts, swept):
    _, tracker, _ = parts
    label = _label()
    goal = _made(api, label, repos=[REPO])
    ref = tracker.add(REPO, _number(), labels=[label])
    _post(api, f"/v1/goals/{goal['id']}/pause")

    _turn(app)
    assert _link(ref) is None and tracker.reads.count(label) == 1, "read when the goal started, and not while paused"
    before = looks()
    _post(api, f"/v1/goals/{goal['id']}/resume")
    look_ended(before)

    assert _link(ref)["goal_id"] == goal["id"], "with no turn of the pass"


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
    calls = _places(monkeypatch, (OTHER, "it changes the client"))
    label = _label()
    goal = _made(api, label, watch={"repos": []})
    ref = tracker.jira(f"WATCH-{_number()}", label, title="Client times out", body="Fix the client.")

    _turn(app)

    link = _link(ref)
    assert (link["repo"], link["repo_reason"], link["held_kind"]) == (OTHER, "it changes the client", None)
    assert calls == [("Client times out", "Fix the client.", [REPO, OTHER])], "offered what its owner can push to"
    assert _goal(goal["id"])["repos"] == [OTHER]


def test_the_sweep_works_in_the_repo_the_watch_picked_in_a_goal_with_two_repos(api, app, parts, monkeypatch):
    _, tracker, tasks = parts
    _owner_can_push_to(monkeypatch, REPO, OTHER)
    _places(monkeypatch, (OTHER, "it changes the client"))
    label = _label()
    goal = _made(api, label, repos=[REPO])
    # The tracker cannot tell its repo: with two repos in the goal, the sweep once held it and asked its owner.
    ref = tracker.jira(f"WATCH-{_number()}", label, title="Client times out", body="Fix the client.")

    _turn(app)

    link = _link(ref)
    assert _goal(goal["id"])["repos"] == [REPO, OTHER]
    assert (link["repo"], link["held_kind"]) == (OTHER, None), link["held_reason"]
    [task] = [t for t in tasks.tasks.values() if t["external_ref"] == ref]
    assert task["repo"] == OTHER and link["task_id"] == task["id"]


def test_an_issue_held_for_its_repo_is_placed_again_once_it_names_one(api, app, parts, swept, monkeypatch):
    _, tracker, _ = parts
    _owner_can_push_to(monkeypatch, REPO, OTHER)
    calls = _places(monkeypatch, None)
    label = _label()
    goal = _made(api, label, repos=[REPO, OTHER])
    ref = tracker.jira(f"WATCH-{_number()}", label)
    _turn(app)
    _turn(app)
    assert _link(ref)["held_kind"] == "no_repo" and len(calls) == 1, "with nothing new, no model is asked again"

    tracker.issues[ref] = dataclasses.replace(tracker.issues[ref], body=f"Fix it.\n\nRepo: {OTHER}\n")
    _turn(app)

    link = _link(ref)
    assert (link["repo"], link["held_kind"], link["held_reason"]) == (OTHER, None, None) and len(calls) == 1
    assert _goal(goal["id"])["repos"] == [REPO, OTHER]
    assert swept == [goal["id"], goal["id"]], "swept when it joined, and again when it got its repo"


def _held_as_the_sweep_once_left_it(ref):
    """Held for its repo though the planner had picked one: what the sweep did to every picked issue of a goal
    with two repos."""
    with db.session(autocommit=True) as conn:
        store.set_link_held(conn, ref, "it names none of the goal's repos", "no_repo")


def test_an_issue_held_with_a_pick_that_was_never_used_is_picked_again_once(api, app, parts, swept, monkeypatch):
    _, tracker, _ = parts
    _owner_can_push_to(monkeypatch, REPO, OTHER)
    _places(monkeypatch, (OTHER, "the first pick"))
    label = _label()
    _made(api, label, repos=[REPO])
    ref = tracker.jira(f"WATCH-{_number()}", label)
    _turn(app)
    _held_as_the_sweep_once_left_it(ref)

    again = _places(monkeypatch, (REPO, "its project's earlier issues went there"))
    _turn(app)
    _turn(app)

    link = _link(ref)
    assert (link["repo"], link["repo_reason"]) == (REPO, "its project's earlier issues went there")
    assert (link["held_kind"], link["held_reason"]) == (None, None)
    assert len(again) == 1, "with its repo it is held no more, so it is not picked a third time"


def test_a_second_pick_that_names_no_repo_is_not_asked_for_again(api, app, parts, swept, monkeypatch):
    _, tracker, _ = parts
    _owner_can_push_to(monkeypatch, REPO, OTHER)
    _places(monkeypatch, (OTHER, "the first pick"))
    label = _label()
    _made(api, label, repos=[REPO])
    ref = tracker.jira(f"WATCH-{_number()}", label)
    _turn(app)
    _held_as_the_sweep_once_left_it(ref)

    again = _places(monkeypatch, None)
    _turn(app)
    _turn(app)

    link = _link(ref)
    assert (link["held_kind"], link["repo_reason"]) == ("no_repo", None) and "picked" in link["held_reason"]
    assert len(again) == 1


def test_a_jira_issue_with_no_pick_or_a_repo_its_owner_cannot_push_to_is_held_as_no_repo(
    api, app, parts, swept, monkeypatch
):
    _, tracker, _ = parts
    _owner_can_push_to(monkeypatch, REPO, OTHER)
    _places(monkeypatch, None)
    label = _label()
    goal = _made(api, label, repos=[REPO, OTHER])
    nothing = tracker.jira(f"WATCH-{_number()}", label)
    forbidden = tracker.jira(f"WATCH-{_number()}", label, body="Repo: someone/else\n")

    _turn(app)

    assert _link(nothing)["held_kind"] == "no_repo" and "picked" in _link(nothing)["held_reason"]
    assert _link(forbidden)["held_kind"] == "no_repo" and "someone/else" in _link(forbidden)["held_reason"]
    assert "cannot push" in _link(forbidden)["held_reason"]
    assert _goal(goal["id"])["repos"] == [REPO, OTHER], "a held issue adds no repo"


def test_an_issue_that_names_no_repo_works_in_the_one_repo_its_goal_works_in(api, app, parts, monkeypatch):
    """VL-16462: a labeled issue that names no repo, on a goal that works in one repo, was held as Muxxy not knowing
    its repo when the model picked none. The goal's one repo is where it works, as jira.repo_for says."""
    _, tracker, tasks = parts
    _owner_can_push_to(monkeypatch, REPO, OTHER)
    _places(monkeypatch, None)
    label = _label()
    goal = _made(api, label, repos=[REPO])
    tracker.goal_repos = (REPO,)
    ref = tracker.jira(f"WATCH-{_number()}", label, title="Pencils open the right field", body="Fix it.")

    _turn(app)
    _post(api, f"/v1/goals/{goal['id']}/sweep")

    link = _link(ref)
    assert (link["repo"], link["held_kind"]) == (REPO, None), link["held_reason"]
    assert [t["repo"] for t in tasks.tasks.values() if t["external_ref"] == ref] == [REPO]


def test_an_issue_held_for_its_repo_on_a_one_repo_goal_is_let_go_by_the_next_sweep(api, app, parts, monkeypatch):
    """One held before this fix (VL-16462), with no task yet, goes on at the next sweep, in the goal's one repo."""
    _, tracker, tasks = parts
    _owner_can_push_to(monkeypatch)
    _places(monkeypatch, None)
    label = _label()
    goal = _made(api, label, repos=[REPO])
    tracker.goal_repos = (REPO,)
    ref = tracker.jira(f"WATCH-{_number()}", label, body="Fix it.")
    _turn(app)
    assert (_link(ref)["held_kind"], _link(ref)["task_id"]) == ("no_repo", None)
    _owner_can_push_to(monkeypatch, REPO)

    _post(api, f"/v1/goals/{goal['id']}/sweep")

    link = _link(ref)
    assert (link["repo"], link["held_kind"]) == (REPO, None), link["held_reason"]
    assert [t["repo"] for t in tasks.tasks.values() if t["external_ref"] == ref] == [REPO]


@pytest.mark.parametrize("repos", [[REPO, OTHER]], ids=["two-repos"])
def test_a_jira_goal_keeps_the_watchs_hold_for_an_issues_repo_until_its_text_names_one(
    api, app, parts, monkeypatch, repos
):
    """A goal with several repos gives an issue that names none no repo (jira.repo_for): the sweep keeps the
    watch's hold, and runs nothing, until the issue's text names a repo its owner can push to. The watch's reason stays: it says
    what the owner can push to, which the sweep does not know."""
    _, tracker, tasks = parts
    _owner_can_push_to(monkeypatch, REPO)
    _places(monkeypatch, None)
    label = _label()
    goal = _made(api, label, repos=repos)
    tracker.goal_repos = tuple(repos)
    forbidden = tracker.jira(f"WATCH-{_number()}", label, body="Fix it.\n\nRepo: someone/else\n")
    unnamed = tracker.jira(f"WATCH-{_number()}", label)

    _turn(app)
    _post(api, f"/v1/goals/{goal['id']}/sweep")
    _turn(app)
    _post(api, f"/v1/goals/{goal['id']}/sweep")

    for ref in (forbidden, unnamed):
        link = _link(ref)
        assert (link["held_kind"], link["task_id"]) == ("no_repo", None), link
    reason = _link(forbidden)["held_reason"]
    assert "someone/else" in reason and "cannot push" in reason, "the watch's reason stays"
    assert "picked" in _link(unnamed)["held_reason"], "the watch's reason stays"
    assert [t for t in tasks.tasks.values() if t["external_ref"] in (forbidden, unnamed)] == []

    tracker.issues[unnamed] = dataclasses.replace(tracker.issues[unnamed], body=f"Fix it.\n\nRepo: {REPO}\n")
    _turn(app)

    link = _link(unnamed)
    assert (link["repo"], link["held_kind"]) == (REPO, None)
    [task] = [t for t in tasks.tasks.values() if t["external_ref"] == unnamed]
    assert task["repo"] == REPO and _link(forbidden)["held_kind"] == "no_repo"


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
    assert _link(ref)["goal_id"] == goal["id"]
    assert tracker.reads.count(label) == 3, "when the goal started, and by each turn"


def _minute_sweep(app, goal, errors=()):
    """The planner's minute sweep of the goal, as its pass keeps what it could not do (service.each). The sweep
    itself is not what these tests look at."""
    import asyncio

    async def one(goal):
        return SweepResult(goal["id"], errors=list(errors))

    asyncio.run(app.state.each([goal], one, "sweep", is_swept))


def test_a_read_error_goes_once_a_read_succeeds_with_nothing_to_take_in(api, app, parts, swept):
    _, tracker, _ = parts
    goal = _made(api, _label(), repos=[REPO])
    tracker.unreadable = True
    _turn(app)
    assert app.state.sweeps[goal["id"]]["errors"]
    assert api.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["standing"]["state"] != "watching"

    tracker.unreadable = False
    _turn(app)

    assert swept == [] and app.state.sweeps[goal["id"]]["errors"] == []
    page = api.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert page["standing"]["state"] == "watching"
    shown = page["sweep"]
    assert shown["errors"] == [] and shown["by_source"] == {label_watch.SOURCE: []}


def test_a_look_records_when_it_read_the_label_and_a_failed_read_records_nothing(api, app, parts, swept):
    _, tracker, _ = parts
    tracker.unreadable = True
    goal = _made(api, _label(), repos=[REPO])
    assert "read_at" not in _goal(goal["id"])["watch"]
    assert "read_at" not in api.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["watch"]

    events, _, _ = parts
    tracker.unreadable = False
    _turn(app)

    read_at = _goal(goal["id"])["watch"]["read_at"]
    assert read_at and api.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["watch"]["read_at"] == read_at

    def told() -> list:
        """The changes that say this goal's watch read its label. A turn looks at every watching goal on the
        worker's database, and a test before this one may have left one open there."""
        return [
            p
            for t, p in events.events
            if t == "goal_changed" and p["goal_id"] == goal["id"] and p["changes"].get("watch", {}).get("read_at")
        ]

    assert len(told()) == 1
    _turn(app)
    assert len(told()) == 1


def test_the_minute_sweep_keeps_a_read_error_until_a_read_succeeds(api, app, parts, swept, caplog):
    _, tracker, _ = parts
    label = _label()
    goal = _made(api, label, repos=[REPO])
    _minute_sweep(app, goal)
    swept_at = app.state.sweeps[goal["id"]]["at"]
    tracker.unreadable = True

    with caplog.at_level(logging.WARNING, logger="meta_harness.planner"):
        _turn(app)
        _minute_sweep(app, goal)
        _minute_sweep(app, goal, errors=["o/r: GitHub answered 502"])
        _turn(app)

    kept = app.state.sweeps[goal["id"]]
    [problem, failed] = kept["errors"]
    assert label in problem and "did not answer" in problem and failed == "o/r: GitHub answered 502"
    assert kept["at"] != swept_at, "the sweep's time is its own"
    swept_at = kept["at"]
    shown = api.get("/v1/supervisor", headers=OPERATOR).json()["sweeps_failing"][goal["id"]]
    assert shown["by_source"] == {label_watch.SOURCE: [problem], "sweep": [failed]}
    warned = [r for r in caplog.records if r.levelno == logging.WARNING and goal["id"] in r.getMessage()]
    assert len(warned) == 2, "each list logs once, when it changes: the read error is not wiped and logged again"

    tracker.unreadable = False
    _turn(app)

    assert app.state.sweeps[goal["id"]]["errors"] == [failed]
    assert app.state.sweeps[goal["id"]]["at"] == swept_at, "a look does not move the time of the next sweep"


def test_a_goal_the_watch_stops_reading_loses_its_read_error_at_the_next_turn(api, app, parts, swept):
    _, tracker, _ = parts
    goal = _made(api, _label(), repos=[REPO])
    tracker.unreadable = True
    _turn(app)
    assert app.state.sweeps[goal["id"]]["errors"]
    _post(api, f"/v1/goals/{goal['id']}/watch", on=False)

    _turn(app)

    assert app.state.sweeps[goal["id"]]["errors"] == []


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
    # The Advanced setting leaves it out here, so its default applies: MH_LABEL_WATCH_SECONDS, else 300.
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", None)
    advanced_values.given(monkeypatch).pop("label_watch_seconds", None)
    monkeypatch.delenv("MH_LABEL_WATCH_SECONDS", raising=False)
    assert label_watch.every_seconds() == 300 and fallback.DEFAULTED == {}
    monkeypatch.setenv("MH_LABEL_WATCH_SECONDS", "60")
    assert label_watch.every_seconds() == 60
    monkeypatch.setenv("MH_LABEL_WATCH_SECONDS", "soon")
    with caplog.at_level(logging.ERROR, logger="meta_harness.settings"):
        assert label_watch.every_seconds() == 300
    assert "MH_LABEL_WATCH_SECONDS" in caplog.text and "MH_LABEL_WATCH_SECONDS" in fallback.DEFAULTED


def test_an_environment_value_between_0_and_a_minute_is_held_to_a_minute_and_logged(monkeypatch, caplog):
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", None)
    document = advanced_values.given(monkeypatch)
    document.pop("label_watch_seconds", None)
    monkeypatch.setenv("MH_LABEL_WATCH_SECONDS", "10")
    with caplog.at_level(logging.ERROR, logger="meta_harness.settings"):
        assert label_watch.every_seconds() == 60
    assert "advanced.label_watch_seconds" in fallback.DEFAULTED
    document["label_watch_seconds"] = 120
    assert label_watch.every_seconds() == 120 and "advanced.label_watch_seconds" not in fallback.DEFAULTED


def test_the_planner_always_starts_the_pass_and_asks_its_pace_before_each_wait(parts, monkeypatch):
    """The label watch keeps its timer, whatever other passes do. A tracker sends Muxxy no event, so a goal that
    watches a label finds its new issues only by reading the tracker on a pace."""
    started, no_timer = [], []
    monkeypatch.setattr(
        passes, "every", lambda name, seconds, turn, everywhere=False, **_: started.append((name, seconds))
    )
    monkeypatch.setattr(passes, "on", lambda name, turn, **_: no_timer.append(name))
    events, tracker, tasks = parts
    app = create_app(
        events, tracker, tasks, operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=1, titler=_no_title
    )
    with TestClient(app):
        pass
    assert [seconds for name, seconds in started if name == "label watch"] == [label_watch.pace]
    assert no_timer and "label watch" not in no_timer

    document = advanced_values.given(monkeypatch, label_watch_seconds=0)
    assert label_watch.pace() == label_watch.OFF_SECONDS == 60, "off: the pass reads the setting again in a minute"
    document["label_watch_seconds"] = 300
    assert label_watch.pace() == 300


def test_at_0_a_turn_looks_at_no_goal_and_a_value_saved_after_looks_again_with_no_restart(app, monkeypatch):
    looked = []

    async def looks(hooks):
        looked.append(hooks)

    monkeypatch.setattr(label_watch, "looks", looks)
    document = advanced_values.given(monkeypatch, label_watch_seconds=0)
    _turn(app)
    assert looked == [], "every watch is off"

    document["label_watch_seconds"] = 120
    _turn(app)
    assert looked == [app.state.label_watch]
