"""A met goal is never swept again, so its follow-up look files the follow-ups its last sweep could not, every hour for
a week after it ended and then once a day until each is filed (sweep.follow_up_goal, planner/follow_ups.py). A paused
goal's sweep files them once it resumes. No model, tracker or code host is called."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, outbound
from meta_harness.planner import follow_ups, issue_builder, service, sweep, themes
from meta_harness.planner.service import create_app
from meta_harness.trackers.base import TrackerError

from .test_planner import (  # noqa: F401 - the fixtures these tests run on
    OPERATOR,
    REPO,
    Events,
    FakeTasks,
    FakeTracker,
    _goal,
    _label,
    _no_title,
    _number,
    _sweep,
    migrated,
    registry,
)

pytestmark = pytest.mark.db


class Tracker(FakeTracker):
    """Files follow-up issues, and refuses them while `refuses` is set."""

    def __init__(self) -> None:
        super().__init__()
        self.refuses = False
        self.created: list[str] = []

    async def create_issue(self, repo, title, body, labels):
        if self.refuses:
            raise TrackerError("the tracker is down", retryable=True, status=503)
        ref = self.add(repo, _number(), body=str(body), labels=list(labels), title=str(title))
        self.created.append(ref)
        return self.issues[ref]


@pytest.fixture(autouse=True)
def plain(monkeypatch):
    """The findings' words go out as written, with no writing pass, and no repo has themes."""

    async def passed(text, where, kind, source, provenance=None):
        return outbound.Checked(str(text), outbound.Context(outbound.destination_of(where), kind, source, provenance))

    monkeypatch.setattr(follow_ups.outbound, "for_tracker", passed)
    monkeypatch.setattr(follow_ups.outbound, "writing_outcomes", lambda checked: [])
    monkeypatch.setattr(issue_builder.writing, "record", lambda *a, **k: None)
    monkeypatch.setattr(themes, "settings", lambda: {"security_alerts": "", "repos": {}})


@pytest.fixture
def parts():
    return Events(), Tracker(), FakeTasks()


@pytest.fixture
def api(parts):
    events, tracker, tasks = parts
    app = create_app(
        events, tracker, tasks, operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0, titler=_no_title
    )
    with TestClient(app) as client:
        yield client


def _merged(api, parts, label: str) -> tuple[dict, str, str]:
    """A goal whose one task merged its pull request after a review round left a follow-up, with the issue still
    open. Returns the goal, the issue's ref and the pull request's address."""
    events, tracker, tasks = parts
    goal = _goal(api, label)
    ref = tracker.add(REPO, _number(), labels=[label])
    _sweep(api, goal)
    [task] = [t for t in tasks.tasks.values() if t["external_ref"] == ref]
    pr_url = f"https://github.com/{REPO}/pull/{_number() % 10**6}"
    # A file of its own, so no other test's follow-up already holds this finding.
    finding = {"path": f"src/{uuid.uuid4().hex[:8]}.py", "line": 3, "body": "`load` reads the file twice."}
    for event_type, payload in (
        ("review_submitted", {"findings": [finding]}),
        ("pull_request_reviewed", {"round": 1, "follow_ups": [1]}),
        ("pull_request_merged", {"pr_url": pr_url}),
    ):
        events.emit(event_type, payload, task_id=task["id"])
    task.update(status="closed", pr_url=pr_url)
    return goal, ref, pr_url


def _follow_ups_ref(ref: str) -> str | None:
    with db.connect(autocommit=True) as conn:
        return conn.execute("SELECT follow_ups_ref FROM planner.issue_link WHERE ref = %s", (ref,)).fetchone()[0]


def _met_refused(api, parts) -> tuple[dict, str, str]:
    """A goal met by the sweep that the tracker refused its last follow-ups at, and the tracker answering again.
    Returns the met goal, the issue's ref and the pull request's address."""
    _, tracker, _ = parts
    goal, ref, pr_url = _merged(api, parts, _label())
    tracker.issues[ref].state = "closed"
    tracker.refuses = True

    swept = _sweep(api, goal)
    met = api.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()

    assert swept["met"] is True and met["status"] == "met"
    assert tracker.created == [] and any("its follow-ups could not be filed" in e for e in swept["errors"])
    assert _follow_ups_ref(ref) is None, "the closed link waits for a later look"
    assert goal["id"] not in {g["id"] for g in sweep.swept_goals()}, "no sweep covers a met goal again"
    tracker.refuses = False
    return met, ref, pr_url


async def test_a_met_goal_files_the_follow_ups_the_tracker_refused_at_its_last_sweep(api, parts):
    events, tracker, tasks = parts
    met, ref, pr_url = _met_refused(api, parts)
    looked = await sweep.follow_up_goal(met, tracker, tasks, events)

    assert looked.follow_ups == tracker.created and len(tracker.created) == 1 and not looked.errors
    assert _follow_ups_ref(ref) == tracker.created[0]
    filed = [p for t, p in events.events if t == "follow_ups_filed"]
    assert filed == [
        {"ref": tracker.created[0], "from_ref": ref, "goal_id": met["id"], "pr_url": pr_url, "findings": 1}
    ]

    again = await sweep.follow_up_goal(met, tracker, tasks, events)

    assert again.follow_ups == [] and len(tracker.created) == 1, "a second look files nothing again"


def _ended(api, goal: dict, when: datetime) -> dict:
    """The goal as it reads once it ended at WHEN."""
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET closed_at = %s WHERE id = %s", (when, goal["id"]))
    ended = api.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert ended["status"] == "met"
    return ended


async def test_a_goal_that_ended_weeks_ago_files_its_follow_ups_once_the_tracker_takes_them(api, parts, monkeypatch):
    """However long the tracker failed to take them. Its days' looks try, and its other hourly looks pay for no writing."""
    events, tracker, tasks = parts
    met, ref, _ = _met_refused(api, parts)
    now = datetime.now(UTC)
    monkeypatch.setattr(sweep, "FOLLOW_UPS_FROM", now - timedelta(days=60))
    ended = _ended(api, met, now - timedelta(days=30))

    tracker.refuses = True
    refused = await sweep.follow_up_goal(ended, tracker, tasks, events, late=True)
    assert any("its follow-ups could not be filed" in e for e in refused.errors) and _follow_ups_ref(ref) is None
    tracker.refuses = False

    hourly = await sweep.follow_up_goal(ended, tracker, tasks, events)
    assert hourly.follow_ups == [] and tracker.created == []

    daily = await sweep.follow_up_goal(ended, tracker, tasks, events, late=True)
    assert daily.follow_ups == tracker.created and len(tracker.created) == 1 and not daily.errors
    assert _follow_ups_ref(ref) == tracker.created[0]


def test_one_look_a_day_files_the_follow_ups_of_goals_that_ended_longer_ago(parts, monkeypatch):
    """Each turn here has an hourly look due, and only the first has the day's."""
    events, tracker, tasks = parts
    turns, looks = {}, []

    async def looked(goal, tracker, tasks, events, host=None, late=False):
        looks.append((goal["id"], late))
        return sweep.SweepResult(goal["id"])

    monkeypatch.setattr(
        service.passes, "every", lambda name, seconds, turn, everywhere=False, **_: turns.update({name: turn})
    )
    monkeypatch.setattr(service.passes, "on", lambda *_, **__: None)
    monkeypatch.setattr(tasks, "unnamed", lambda: [], raising=False)
    monkeypatch.setattr(tasks, "unnamed", lambda: [], raising=False)
    monkeypatch.setattr(service, "follow_up_goal", looked)
    app = create_app(
        events, tracker, tasks, operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=1, titler=_no_title
    )
    with TestClient(app) as client:
        # The pass reads each goal again when its turn comes, so the goal is one the database has.
        ended = _goal(client, _label())
        with db.connect(autocommit=True) as conn:
            conn.execute("UPDATE planner.goal SET status = 'met' WHERE id = %s", (ended["id"],))
        monkeypatch.setattr(service, "followed_up_goals", lambda: [{**ended, "status": "met"}])
        with db.connect(autocommit=True) as conn:
            conn.execute("DELETE FROM planner.pass_due WHERE name = 'late follow-ups'")
        for _ in range(2):
            with db.connect(autocommit=True) as conn:
                conn.execute("DELETE FROM planner.pass_due WHERE name = 'follow-up'")
            # The timer's turn, which looks at everything.
            client.portal.call(turns["sweep"], service.passes.Woken(everything=True))

    assert looks == [(ended["id"], True), (ended["id"], False)]


async def test_a_goal_that_ended_before_muxxy_filed_an_ended_goals_follow_ups_files_none(api, parts):
    """Those of every older goal would come weeks late, all at once."""
    events, tracker, tasks = parts
    met, ref, _ = _met_refused(api, parts)
    ended = _ended(api, met, sweep.FOLLOW_UPS_FROM - timedelta(hours=1))

    looked = await sweep.follow_up_goal(ended, tracker, tasks, events, late=True)

    assert looked.follow_ups == [] and tracker.created == []
    assert _follow_ups_ref(ref) is None and "follow_ups_filed" not in events.types()


async def test_a_paused_goals_look_leaves_its_follow_ups_to_its_sweep_once_it_resumes(api, parts):
    events, tracker, tasks = parts
    goal, ref, _ = _merged(api, parts, _label())
    paused = api.post(f"/v1/goals/{goal['id']}/pause", headers=OPERATOR).json()
    tracker.issues[ref].state = "closed"

    looked = await sweep.follow_up_goal(paused, tracker, tasks, events)

    assert looked.closed == [ref], "the look records the close"
    assert looked.follow_ups == [] and tracker.created == [] and _follow_ups_ref(ref) is None

    assert api.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR).status_code == 200
    _sweep(api, goal)

    assert len(tracker.created) == 1 and _follow_ups_ref(ref) == tracker.created[0]
