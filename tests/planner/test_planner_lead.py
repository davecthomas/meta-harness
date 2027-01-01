"""A deploy starts the planner's next copy beside the old one (deploy/vm/services.sh, swap_slot). Both serve reads, and
only the copy that leads changes anything (passes.lead): its own work, and every request that may change something
(inbound.changes_wait_for_the_lead). It takes over what a stopped planner left before it leads."""

import asyncio
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

from meta_harness import db, inbound, passes, work
from meta_harness.events import announced
from meta_harness.health import scheduled
from meta_harness.planner import intake
from meta_harness.planner.service import create_app

from .test_planner import OPERATOR, Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker, _feature, _planned, draft

pytestmark = pytest.mark.db


def _old_copy_leads() -> psycopg.Connection:
    """A connection holding the planner's lead, as the copy a deploy replaces does until it has stopped."""
    old = db.session(work.Work.for_deployment("the planner a deploy replaces"), autocommit=True)
    assert passes.take_lead(old, "planner")
    return old


def _app(
    events: Events | None = None, tracker: FakeTracker | None = None, tasks: FakeTasks | None = None, lead: bool = True
):
    return create_app(
        events or Events(), tracker or FakeTracker(), tasks or FakeTasks(), operator_keys={"op-key": "dave"},
        service_keys={}, sweep_seconds=0, titler=_no_title, lead=lead,
    )  # fmt: skip


def _until(check, client: TestClient, seconds: float = 5) -> None:
    for _ in range(int(seconds / 0.02)):
        if check():
            return
        client.portal.call(asyncio.sleep, 0.02)
    raise AssertionError("it did not happen in time")


@pytest.mark.overlapping
def test_a_planner_beside_the_one_that_leads_serves_reads_at_once_and_takes_over_once_that_one_stops(monkeypatch):
    monkeypatch.setattr(passes, "LEAD_ASK_SECONDS", 0.02)
    began: list[str] = []
    monkeypatch.setattr(intake, "begin", lambda: began.append("begin"))
    old = _old_copy_leads()
    try:
        with TestClient(_app()) as client:
            health = client.get("/health").json()
            assert health == {"status": "ok", "leads": False}, "it serves while the old copy still leads"
            assert client.get("/v1/goals", headers=OPERATOR).status_code == 200
            assert began == [], "what a stopped planner left is not taken over while one still runs"

            old.close()  # the old copy has stopped, and its lead goes
            client.portal.call(asyncio.wait_for, passes.leading(), 2)
            assert began == ["begin"], "the takeover ran before this copy led"
            assert client.get("/health").json()["leads"] is True
    finally:
        if not old.closed:
            old.close()
    assert passes.leads(), "a planner that stopped holds no bid"


@pytest.mark.overlapping
def test_the_checks_no_pass_runs_are_retired_as_the_planner_takes_over_and_never_while_the_old_one_leads(
    monkeypatch, conn
):
    """System health counts a missed run of every check it expects (health/scheduled.py). The planner that a deploy
    replaces runs these until it stops, and each run puts its check back."""
    monkeypatch.setattr(passes, "LEAD_ASK_SECONDS", 0.02)
    check, key = announced.CHECK, "check:planner:announced changes"
    asked: list[tuple[str, bool]] = []
    retire = scheduled.Check.retire

    def noted(self: scheduled.Check) -> None:
        asked.append((self.name, passes.leads()))
        retire(self)

    def expected() -> set[str]:
        return {f"check:{one.service}:{one.name}" for one in scheduled.coverage(conn)}

    monkeypatch.setattr(scheduled.Check, "retire", noted)
    check.finish(check.start(datetime.now(UTC)), datetime.now(UTC), True)
    old = _old_copy_leads()
    try:
        with TestClient(_app()) as client:
            assert client.get("/health").json()["leads"] is False
            assert asked == [] and key in expected(), "the old copy still runs the check"

            old.close()
            assert client.portal is not None
            client.portal.call(asyncio.wait_for, passes.leading(), 2)
            assert asked == [(check.name, False), (scheduled.EVENTS_CHECK, False), (scheduled.EVENTS_CHECK, False)], (
                "each is retired in the takeover, before this copy leads"
            )
            assert key not in expected() and key in scheduled.retired(conn, datetime.now(UTC))
    finally:
        if not old.closed:
            old.close()


@pytest.mark.overlapping
def test_a_change_on_the_copy_that_does_not_lead_waits_for_the_lead(monkeypatch):
    """Two copies changing one goal at once would each hold a lock of their own process."""
    monkeypatch.setattr(passes, "LEAD_ASK_SECONDS", 0.02)
    old = _old_copy_leads()
    try:
        with TestClient(_app()) as client:
            answers: list = []
            asking = threading.Thread(target=lambda: answers.append(_feature(client)))
            asking.start()
            time.sleep(0.3)
            assert not answers, "the new goal waits while the old copy leads"
            assert client.get("/v1/goals", headers=OPERATOR).status_code == 200, "a read goes on"

            old.close()
            asking.join(10)
            assert answers and answers[0]["id"], "once this copy leads, the change is made"
    finally:
        if not old.closed:
            old.close()


@pytest.mark.overlapping
def test_a_change_that_waits_too_long_for_the_lead_is_told_to_ask_again(monkeypatch):
    monkeypatch.setattr(inbound, "LEAD_WAIT_SECONDS", 0.1)
    old = _old_copy_leads()
    try:
        with TestClient(_app()) as client:
            answer = client.post("/v1/goals", headers=OPERATOR, json={"title": "t", "repos": ["acme/app"]})
            assert answer.status_code == 503, "nothing acted on it, so the caller asks again"
    finally:
        old.close()


@pytest.mark.overlapping
def test_an_approval_pressed_during_a_deploy_files_each_issue_once(monkeypatch):
    """An approval started on the copy that did not lead yet was carried on a second time by that copy once it led,
    as an approval a stopped planner left, and filed the plan's issue twice."""
    monkeypatch.setattr(passes, "LEAD_ASK_SECONDS", 0.02)
    events, tracker, tasks = Events(), WritingTracker(), FakeTasks()
    filed: list[str] = []
    create = tracker.create_issue

    async def counted(*args, **kwargs):
        filed.append(args[1])
        return await create(*args, **kwargs)

    with TestClient(_app(events, tracker, tasks, lead=False)) as before:
        goal = _feature(before)
        _planned(before, events, tasks, goal, [draft("store")])
    # A deploy: the old copy leads, and the new one serves beside it.
    old = _old_copy_leads()
    try:
        with TestClient(_app(events, tracker, tasks)) as client:
            tracker.create_issue = counted
            answers: list = []
            approving = threading.Thread(
                target=lambda: answers.append(client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR))
            )
            approving.start()
            time.sleep(0.3)
            assert not filed, "the approval waits for the lead"
            old.close()
            approving.join(20)
            _until(lambda: answers, client)
            client.portal.call(asyncio.sleep, 0.5)
            assert len(filed) == 1, f"the plan's issue was filed {len(filed)} times"
    finally:
        if not old.closed:
            old.close()


def test_every_goal_lock_in_the_planner_waits_for_the_lead():
    """The goal's lock is a lock in one process. Every holder takes it through goal_lock, which waits for the lead,
    so a save, a sweep or a cancel in one copy never meets one in the other."""
    import inspect

    from meta_harness.planner import service

    package = Path(service.__file__).parent
    holders = [path.name for path in package.glob("*.py") if "locks.setdefault" in path.read_text()]
    assert holders == ["service.py"], f"a goal lock taken outside goal_lock: {holders}"
    source = inspect.getsource(service.create_app)
    assert source.count("locks.setdefault") == 1, "one lock helper holds every goal"
    assert "await passes.leading()" in source.split("async def goal_lock", 1)[1].split("yield", 1)[0]


@pytest.mark.overlapping
def test_a_read_of_the_plan_on_the_copy_that_does_not_lead_starts_no_collecting(monkeypatch):
    """A read collected a finished planning run's drafts into the plan: on the copy that did not lead yet, beside the
    old copy's sweep, both sized every draft and could save the plan twice."""
    from meta_harness.planner import planning

    monkeypatch.setattr(passes, "LEAD_ASK_SECONDS", 0.02)
    events, tracker, tasks = Events(), FakeTracker(), FakeTasks()
    with TestClient(_app(events, tracker, tasks, lead=False)) as before:
        goal = _feature(before)
    assert goal.get("plan_task_id"), "the new goal plans"
    collected: list[str] = []

    async def collect(goal: dict, *args, **kwargs) -> None:
        collected.append(goal["id"])

    monkeypatch.setattr(planning, "collect", collect)
    old = _old_copy_leads()
    try:
        with TestClient(_app(events, tracker, tasks)) as client:
            assert client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR).status_code == 200
            assert collected == [], "the copy that does not lead shows the plan as it stands"
            old.close()
            client.portal.call(asyncio.wait_for, passes.leading(), 2)
            client.get(f"/v1/goals/{goal['id']}/plan", headers=OPERATOR)
            assert collected == [goal["id"]], "once it leads, it collects"
    finally:
        if not old.closed:
            old.close()


@pytest.mark.overlapping
def test_no_header_lets_a_change_past_the_lead(monkeypatch):
    """A change marked harmless to send twice once went past the gate: an Approve sent that way ran on both copies."""
    monkeypatch.setattr(inbound, "LEAD_WAIT_SECONDS", 0.1)
    old = _old_copy_leads()
    try:
        with TestClient(_app()) as client:
            marked = {**OPERATOR, "X-MH-Repeatable": "1"}
            answer = client.post("/v1/goals", headers=marked, json={"title": "t", "repos": ["acme/app"]})
            assert answer.status_code == 503 and answer.headers["X-MH-Not-Sent"] == "1"
    finally:
        old.close()
