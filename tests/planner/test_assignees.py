# Created by the meta-harness in run t-ad0990f39f2b:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""The planner assigns each issue it creates or starts to the person the goal names, or to its owner
(assignees.py).

The planner's API runs against Postgres with fakes for the tracker, the Task API and the event service. No
model and no GitHub is called.
"""

import asyncio
import contextlib
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from meta_harness import db
from meta_harness.events.client import stable_event_id
from meta_harness.planner import assignees, settings, sizing, updates
from meta_harness.planner.service import create_app
from meta_harness.trackers.base import Moved, unknown_person

from .test_planner import OPERATOR, Events, FakeTasks, _label, _no_title, _number, migrated, registry  # noqa: F401
from .test_planning import WritingTracker, _feature, _planned, draft
from .test_updates import Writer

REPO = "davecthomas/meta-harness"
OWNER = "dave@example.com"
CHECKS = "## Acceptance checks\n\n- make test"


class AssigningTracker(WritingTracker):
    """A tracker that lists people and assigns its issues, as the adapters do: a person it does not know is
    refused before anything changes, and an issue with an assignee keeps it."""

    def __init__(self):
        super().__init__()
        # The people who can be assigned, by id, with their name and email as Jira shows them.
        self.listed = {"dave-gh": f"Dave ({OWNER})", "ana": "Ana (ana@example.com)"}
        self.assigned: dict[str, str] = {}
        self.assign_calls: list[tuple[str, str]] = []

    async def choices(self, setting, scope=None):
        return [{"value": person, "label": label} for person, label in self.listed.items()]

    async def assignee(self, ref):
        return self.assigned.get(ref, "")

    async def assign(self, ref, person):
        self.assign_calls.append((ref, person))
        if person not in self.listed:
            raise unknown_person(ref, person, "the people who can be assigned issues")
        if self.assigned.get(ref):
            return False
        self.assigned[ref] = person
        return True


class Sizer:
    """Sizes the refs in `large` large, so they are held for a split, and every other issue small."""

    def __init__(self):
        self.large: set[str] = set()

    async def __call__(self, issue):
        size = "large" if issue.ref in self.large else "small"
        answer = {"size": size, "reasons": [], "missing": [], "split": ["One", "Two"] if size == "large" else []}
        return sizing.parse(answer, issue, "openai-decisions:gpt-6-luna", "0.0002")


@pytest.fixture
def world(monkeypatch):
    monkeypatch.delenv("MH_CONFIG_SOURCE", raising=False)
    events, tracker, tasks, sizer = Events(), AssigningTracker(), FakeTasks(), Sizer()
    tracker.sizer = sizer
    app = create_app(
        events,
        tracker,
        tasks,
        operator_keys={"op-key": OWNER},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
        sizer=sizer,
    )
    with TestClient(app) as client:
        with _connected(OWNER, "dave-gh"):
            yield client, events, tracker, tasks


@contextlib.contextmanager
def _connected(identity: str, login: str) -> Iterator[None]:
    """The user has connected GitHub as login, until this ends."""
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.github_connection (identity, login, state) VALUES (%s, %s, 'connected') "
            "ON CONFLICT (identity) DO UPDATE SET login = EXCLUDED.login",
            (identity, login),
        )
    try:
        yield
    finally:
        with db.connect(autocommit=True) as conn:
            conn.execute("DELETE FROM planner.github_connection WHERE identity = %s", (identity,))


def _payloads(events, event_type: str) -> list[dict]:
    return [p for t, p in events.events if t == event_type]


def _goal(client, **fields) -> dict:
    body = {"statement": "Fix bugs", "repos": [REPO], "label": _label(), **fields}
    created = client.post("/v1/goals", json=body, headers=OPERATOR)
    assert created.status_code == 201, created.text
    goal = created.json()
    assert client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR).status_code == 200
    return goal


def _sweep(client, goal: dict) -> dict:
    swept = client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)
    assert swept.status_code == 200, swept.text
    return swept.json()


def _task(tasks, ref: str) -> dict:
    return next(t for t in tasks.tasks.values() if t["external_ref"] == ref)


def test_a_plans_issues_are_assigned_to_the_goals_owner_as_they_are_created(world):
    client, events, tracker, tasks = world
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("store"), draft("api", ("store",))])

    approved = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)

    assert approved.status_code == 200, approved.text
    refs = [issue.ref for issue in tracker.created]
    assert len(refs) == 2
    assert tracker.assigned == {ref: "dave-gh" for ref in refs}, "the owner is the login they connected"
    assert _payloads(events, "issue_not_assigned") == []


def test_a_splits_parts_are_assigned_as_they_are_created(world, split_by_hand):
    client, events, tracker, tasks = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=f"Everything.\n\n{CHECKS}", labels=[goal["label"]])
    # Held for its size, so the operator splits it.
    tracker.sizer.large.add(ref)
    split_by_hand(ref)
    _sweep(client, goal)
    parts = [{"title": t, "body": f"Part {t}.\n\nPaths: console\n\n{CHECKS}"} for t in ("Titles", "Labels")]

    split = client.post(f"/v1/goals/{goal['id']}/issues/split", json={"ref": ref, "issues": parts}, headers=OPERATOR)

    assert split.status_code == 201, split.text
    created = split.json()["created"]
    assert len(created) == 2
    assert {r: tracker.assigned.get(r) for r in created} == {r: "dave-gh" for r in created}
    assert tracker.assigned[ref] == "dave-gh", "the original gets the same person as its parts"


def _split(client, goal, tracker, by_hand, assignee=""):
    ref = tracker.add(REPO, _number(), body=f"Everything.\n\n{CHECKS}", labels=[goal["label"]])
    if assignee:
        tracker.assigned[ref] = assignee
    tracker.sizer.large.add(ref)
    by_hand(ref)
    _sweep(client, goal)
    parts = [{"title": t, "body": f"Part {t}.\n\nPaths: console\n\n{CHECKS}"} for t in ("Titles", "Labels")]
    split = client.post(f"/v1/goals/{goal['id']}/issues/split", json={"ref": ref, "issues": parts}, headers=OPERATOR)
    assert split.status_code == 201, split.text
    return ref, split.json()["created"]


def test_a_split_issue_with_an_assignee_keeps_it(world, split_by_hand):
    client, events, tracker, tasks = world
    goal = _goal(client)

    ref, created = _split(client, goal, tracker, split_by_hand, assignee="ana")

    assert tracker.assigned[ref] == "ana"
    assert {tracker.assigned[r] for r in created} == {"dave-gh"}


def test_a_refused_person_is_reported_for_the_original_and_the_split_still_happens(world, split_by_hand):
    client, events, tracker, tasks = world
    goal = _goal(client, tracker="github", tracker_settings={"assignee": "ghost"})

    ref, created = _split(client, goal, tracker, split_by_hand)

    assert len(created) == 2 and ref not in tracker.assigned
    assert ref in {p["ref"] for p in _payloads(events, "issue_not_assigned")}
    assert _payloads(events, "issue_split")


async def test_an_original_still_unassigned_is_assigned_then_closed(monkeypatch):
    from meta_harness.planner import closing, splits

    class Tracker(AssigningTracker):
        def __init__(self, refuse=False):
            super().__init__()
            self.order, self.refuse = [], refuse

        async def assign(self, ref, person):
            self.order.append("assign")
            return await super().assign(ref, person)

        async def set_status(self, ref, status):
            self.order.append("close")
            return Moved(status, True)

    async def person(goal, ref):
        return assignees.Who(who[0])

    who = ["dave-gh"]
    monkeypatch.setattr(assignees, "person_for", person)
    monkeypatch.setattr(closing, "post_decision", lambda *a, **k: _true())
    goal = {"id": "g"}
    links = [
        {"ref": "github:o/r#1", "state": "open", "split_into": ["github:o/r#2"], "goal_id": "g"},
        {"ref": "github:o/r#2", "state": "closed", "split_into": None},
    ]
    tracker, events = Tracker(), Events()
    assert await splits.close_done(tracker, links, goal, events) == ["github:o/r#1"]
    assert tracker.order == ["assign", "close"] and tracker.assigned == {"github:o/r#1": "dave-gh"}

    who[0] = "ghost"
    tracker, events = Tracker(), Events()
    assert await splits.close_done(tracker, links, goal, events) == ["github:o/r#1"]
    assert tracker.order == ["assign", "close"] and tracker.assigned == {}
    assert [p["ref"] for p in _payloads(events, "issue_not_assigned")] == ["github:o/r#1"]


async def _true():
    return True


def test_a_taken_in_issue_is_assigned_when_its_task_starts_and_one_with_an_assignee_keeps_it(world):
    client, events, tracker, tasks = world
    goal = _goal(client)
    free = tracker.add(REPO, _number(), body=f"Fix it.\n\n{CHECKS}", labels=[goal["label"]])
    taken = tracker.add(REPO, _number(), body=f"Fix that.\n\n{CHECKS}", labels=[goal["label"]])
    tracker.assigned[taken] = "someone-else"

    _sweep(client, goal)
    assert free not in tracker.assigned, "a queued task has not started: its issue waits"

    for ref in (free, taken):
        _task(tasks, ref)["status"] = "running"
    _sweep(client, goal)

    assert tracker.assigned[free] == "dave-gh"
    assert tracker.assigned[taken] == "someone-else"
    assert all(ref != taken for ref, _ in tracker.assign_calls), "an issue with an assignee is not asked to change"
    calls = len(tracker.assign_calls)
    _sweep(client, goal)
    assert len(tracker.assign_calls) == calls, "each issue is looked at once"


def test_a_person_the_tracker_does_not_know_is_reported_and_the_issue_is_still_created(world):
    client, events, tracker, tasks = world
    goal = _feature(client, tracker="github", tracker_settings={"assignee": "ghost"})
    _planned(client, events, tasks, goal, [draft("store")])

    approved = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)

    assert approved.status_code == 200, approved.text
    [issue] = tracker.created
    assert tracker.assign_calls == [(issue.ref, "ghost")] and tracker.assigned == {}
    [reported] = _payloads(events, "issue_not_assigned")
    assert (reported["goal_id"], reported["ref"], reported["person"]) == (goal["id"], issue.ref, "ghost")
    assert "ghost" in reported["reason"] and "Add ghost to the tracker" in reported["todo"]
    after = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert after["status"] == "active" and issue.ref in {i["ref"] for i in after["issues"]}

    # The goal's page asks the operator about it.
    links = [{"ref": issue.ref, "state": "open"}]
    found = assignees.not_assigned(events, goal["id"], links)
    assert found == [{"ref": issue.ref, "person": "ghost", "todo": reported["todo"]}]
    [need] = assignees.needs(found, [])
    assert (need["ref"], need["action"]) == (issue.ref, "open_issue") and "not assigned to ghost" in need["what"]
    assert assignees.needs(found, [{"ref": issue.ref}]) == [], "a need about the issue already is not repeated"
    assert updates.digest({**_facts(), "not_assigned": found}) != updates.digest(_facts())
    writer = Writer()
    written = asyncio.run(updates.write(after, tasks, events, writer))
    assert writer.calls[0][0]["not_assigned"] == found, "the update's writer is told"
    assert [n["ref"] for n in written["needs_you"] if "not assigned to ghost" in n["what"]] == [issue.ref]


def _facts() -> dict:
    return {"goal": {"status": "active"}, "plan": None, "issues": [], "unstuck": []}


def test_who_is_worked_out_from_the_setting_then_the_owners_own_account_then_nobody(world):
    owner = f"pat-{uuid.uuid4().hex[:8]}@example.com"

    def who(ref: str = f"github:{REPO}#1", **goal) -> assignees.Who:
        return asyncio.run(
            assignees.person_for({"id": "g-1", "repos": [REPO], "created_by": owner, "tracker": "github", **goal}, ref)
        )

    assert who(tracker_settings={"assignee": "ana"}) == assignees.Who("ana", "setting")
    nobody = who()
    assert nobody.person == "" and owner in nobody.why and "connected GitHub" in nobody.why
    with _connected(owner, "pat-gh"):
        assert who() == assignees.Who("pat-gh", "owner")
        assert who(created_by="zed", owner=owner).person == "pat-gh", "the goal's recorded owner, not who made it"
    # The setting names a person of the goal's own tracker: an issue kept in Muxxy goes to the owner.
    assert who("mh:abc", tracker_settings={"assignee": "ana"}) == assignees.Who(owner, "owner")
    assert who("mh:abc", created_by="zed").person == "", "an owner with no email is no console user"


def test_a_jira_owner_is_the_account_they_saved_and_is_never_guessed_from_their_email(world):
    owner = f"pat-{uuid.uuid4().hex[:8]}@example.com"
    goal = {"id": "g-1", "repos": [REPO], "created_by": owner, "tracker": "jira", "tracker_settings": {"project": "AB"}}
    nobody = asyncio.run(assignees.person_for(goal, "jira:AB-1"))
    assert nobody.person == "" and "chosen their account for it in Settings" in nobody.why
    with db.connect(autocommit=True) as conn:
        mine = settings.UserSettings()
        mine.planner.tracker_settings = {"jira": {"project": "AB", "assignee": "acc-pat"}}
        settings.write(conn, owner, mine)
    # At once: nothing is kept from before.
    assert asyncio.run(assignees.person_for(goal, "jira:AB-1")) == assignees.Who("acc-pat", "owner")


def test_only_the_one_person_with_the_users_email_is_suggested():
    people = [{"value": "acc-pat", "label": "Pat (pat@example.com)"}, {"value": "acc-ana", "label": "Ana"}]
    assert assignees.suggested(people, "Pat@Example.com") == "acc-pat"
    assert assignees.suggested(people, "ana@example.com") == "" and assignees.suggested(people, "pat") == ""
    twin = {"value": "acc-pat2", "label": "Pat Two (pat@example.com)"}
    assert assignees.suggested([*people, twin], "pat@example.com") == ""


def test_the_assignee_list_says_who_the_asker_is_and_whom_to_suggest(world):
    client = world[0]
    answer = client.get("/v1/trackers/github/choices/assignee", params={"repos": REPO}, headers=OPERATOR)
    assert answer.status_code == 200, answer.text
    assert (answer.json()["mine"], answer.json()["suggested"]) == ("dave-gh", "dave-gh")


def test_a_refusal_is_dropped_once_the_issue_is_assigned_and_older_goals_are_still_read():
    events = Events()
    goal = {"id": "g-1"}
    who = assignees.Who("ghost", "setting")
    links = [{"ref": "r1", "state": "open"}, {"ref": "r2", "state": "open"}]
    assignees.report(events, goal, "r1", who, "no such user")
    assignees.report(events, goal, "r2", who, "no such user")
    assignees._record_assigned(events, goal, "r1", who, "planner")
    for n in range(7):
        assignees.report(events, {"id": f"other-{n}"}, "x", who, "no such user")
    assert [f["ref"] for f in assignees.not_assigned(events, "g-1", links)] == ["r2"]
    assignees.EVENTS_READ, saved = 3, assignees.EVENTS_READ
    try:
        assert [f["ref"] for f in assignees.not_assigned(events, "g-1", links)] == ["r2"]
    finally:
        assignees.EVENTS_READ = saved


def _refusals(events) -> list[dict]:
    """The issue_not_assigned events the event service stored: one sent twice with the same id is stored once."""
    return [e for e in events.stored.values() if e["event_type"] == assignees.EVENT]


def test_a_refusal_after_the_issue_was_assigned_shows_again_and_a_retried_one_is_recorded_once():
    events, tracker = Events(), AssigningTracker()
    goal = {"id": "g-1", "repos": [REPO], "tracker": "github", "tracker_settings": {"assignee": "ghost"}}
    ref = f"github:{REPO}#7"
    links = [{"ref": ref, "state": "open"}]

    assert not asyncio.run(assignees.assign_new(goal, tracker, ref, events))
    assert not asyncio.run(assignees.assign_new(goal, tracker, ref, events))
    assert len(_refusals(events)) == 1, "the same refusal, tried again, is one event"

    # Someone adds ghost to the tracker, and the next try assigns them.
    tracker.listed["ghost"] = "Ghost"
    assert asyncio.run(assignees.assign_new(goal, tracker, ref, events))
    assert assignees.not_assigned(events, goal["id"], links) == []

    # Later ghost is unassigned and taken off the tracker, and the next try is refused again.
    del tracker.assigned[ref], tracker.listed["ghost"]
    assert not asyncio.run(assignees.assign_new(goal, tracker, ref, events))
    assert not asyncio.run(assignees.assign_new(goal, tracker, ref, events))

    assert len(_refusals(events)) == 2, "the refusal after the assignment is a new event, and its retry is not"
    [found] = assignees.not_assigned(events, goal["id"], links)
    assert (found["ref"], found["person"]) == (ref, "ghost") and "Add ghost to the tracker" in found["todo"]


def test_a_refusal_keeps_its_id_when_the_issue_was_never_assigned_or_its_events_cannot_be_read():
    events = Events()
    goal, who = {"id": "g-1"}, assignees.Who("ghost", "setting")
    before = stable_event_id(assignees.EVENT, "g-1", "r1", "ghost")

    assignees.report(events, goal, "r1", who, "no such user")
    assert [e["event_id"] for e in _refusals(events)] == [before], "a refusal recorded before keeps its id"

    class Unreadable(Events):
        def read(self, *args, **kwargs):
            raise RuntimeError("the event service is down")

    down = Unreadable()
    assignees.report(down, goal, "r1", who, "no such user")
    assert [e["event_id"] for e in _refusals(down)] == [before], "still recorded, as if never assigned"
