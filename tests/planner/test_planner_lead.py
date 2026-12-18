"""A deploy starts the planner's next copy beside the old one (deploy/vm/services.sh, swap_slot). Both serve, and only
the copy that leads does the planner's own work (passes.lead): what a stopped planner left, then its passes."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, passes, work
from meta_harness.planner import intake
from meta_harness.planner.service import create_app

from .test_planner import OPERATOR, Events, FakeTasks, FakeTracker, _no_title, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db


@pytest.mark.overlapping
def test_a_planner_beside_the_one_that_leads_serves_at_once_and_does_its_own_work_once_that_one_stops(monkeypatch):
    monkeypatch.setattr(passes, "LEAD_ASK_SECONDS", 0.02)
    began: list[str] = []
    monkeypatch.setattr(intake, "begin", lambda: began.append("begin"))
    old = db.session(work.Work.for_deployment("the planner a deploy replaces"), autocommit=True)
    assert old.execute("SELECT pg_try_advisory_lock(hashtext('meta-harness lead: planner'))").fetchone()[0]
    app = create_app(
        Events(), FakeTracker(), FakeTasks(), operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0,
        titler=_no_title, lead=True,
    )  # fmt: skip
    try:
        with TestClient(app) as client:
            assert client.get("/health").status_code == 200, "it serves while the old copy still leads"
            assert client.get("/v1/goals", headers=OPERATOR).status_code == 200
            assert began == [], "what a stopped planner left is not taken up while one still runs"

            old.close()  # the old copy stops, and its lead goes
            client.portal.call(asyncio.wait_for, passes.leading(), 2)
            for _ in range(100):
                if began:
                    break
                client.portal.call(asyncio.sleep, 0.02)
            assert began == ["begin"]
    finally:
        if not old.closed:
            old.close()
    assert passes.leads(), "a planner that stopped bids no more"


def test_the_planners_sweep_and_cancel_hold_the_goal_only_where_it_leads():
    """The goal's lock is a lock in one process: a sweep in the copy a deploy replaces and a cancel in the copy that
    replaces it would not stop each other. Both wait for the lead (goal_lock)."""
    import inspect

    from meta_harness.planner import service

    source = inspect.getsource(service.create_app)
    assert "locks.setdefault" in source and source.count("locks.setdefault") == 1, "one lock helper holds every goal"
    assert "await passes.leading()" in source.split("async def goal_lock", 1)[1].split("yield", 1)[0]
