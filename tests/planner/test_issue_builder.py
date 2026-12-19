"""Every issue Muxxy files goes through one builder (planner/issue_builder.py): signed, filed once, recorded by its
creator, moved to its project's pick-up status and assigned, with one retry list for a move that did not happen.

A plan's issues and a split's parts were moved by their own code, which recorded a refused move apart from every
other filer's: the move was never tried again, and a project with no pick-up status was never listed. A goal's own
issues (a base's fix, a raised time limit) were never moved at all, so a strict goal never took them in."""

import asyncio
import dataclasses
import logging
import time
import uuid
from collections.abc import Iterator
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, fallback
from meta_harness.planner import filings, goal_issue, issue_builder, store, updates
from meta_harness.planner.service import create_app
from meta_harness.trackers import TrackerError
from meta_harness.trackers import base as tracker_base
from meta_harness.trackers.base import CHOSEN, MOVED, NO_STATUS, THERE, UNSET, Issue, NoPickupStatus, Ready

from .test_assignees import OWNER, AssigningTracker, Sizer, _connected, _goal, _split
from .test_planner import OPERATOR, Events, FakeTasks, _no_title, migrated, registry  # noqa: F401
from .test_planning import REPO, _feature, _planned, draft
from .test_updates import Writer

PICKUP = "Ready for Development"
SETTING = "trackers.jira.projects.VL.pickup_status"
NO_PICKUP = Ready(UNSET, SETTING, "The Jira project VL has no pick-up status")
REFUSAL = "its workflow has no move to 'Ready for Development' from 'Draft'. Move the issue in Jira"


def spied(monkeypatch: pytest.MonkeyPatch) -> list[issue_builder.Draft]:
    """Each draft the issue builder is asked to write, in order: the builder still writes each one."""
    drafts: list[issue_builder.Draft] = []
    write = issue_builder.write

    async def writing(draft, *args, **kwargs):
        drafts.append(draft)
        return await write(draft, *args, **kwargs)

    monkeypatch.setattr(issue_builder, "write", writing)
    return drafts


class Pickup(AssigningTracker):
    """A tracker with statuses, as a Jira project has: a new issue starts in Draft, and make_ready moves it to the
    project's pick-up status. refusal: the workflow's answer while it refuses the move. pickup: "" while the project
    names none. held: for each issue it moved, whether a goal held it when it was moved."""

    def __init__(self) -> None:
        super().__init__()
        self.status: dict[str, str] = {}
        self.refusal = ""
        self.pickup = PICKUP
        self.held: dict[str, bool] = {}
        self.epics: list[Issue] = []
        self.sizer: Any = None

    async def create_issue(self, repo, title, body, labels, parent=None):
        issue = await super().create_issue(repo, title, body, labels, parent)
        self._at(issue.ref, "Draft")
        return self.issues[issue.ref]

    def _at(self, ref: str, status: str) -> None:
        """Puts the issue in STATUS, and has it say what it waits for, as a Jira issue read back does."""
        self.status[ref] = status
        if ref in self.issues:
            waits = self.pickup if self.pickup and status != self.pickup else ""
            self.issues[ref] = dataclasses.replace(self.issues[ref], status=status, awaits_status=waits)

    async def create_epic(self, repo, title, body, labels):
        number = self.next + 500_000 + len(self.epics)
        epic = Issue(f"github:{repo}#{number}", repo, number, str(title), str(body), list(labels), "open")
        self.epics.append(epic)
        self.issues[epic.ref] = epic
        self.status[epic.ref] = "Draft"
        return epic

    async def ready_status(self) -> tracker_base.Pickup:
        if not self.pickup:
            return tracker_base.Pickup(UNSET, setting=SETTING, said=NO_PICKUP.said)
        return tracker_base.Pickup(CHOSEN, self.pickup, SETTING)

    async def make_ready(self, ref: str) -> Ready:
        if not self.pickup:
            return NO_PICKUP
        if self.refusal:
            raise TrackerError(self.refusal, retryable=False, status=400)
        with db.connect(autocommit=True) as conn:
            found = conn.execute("SELECT 1 FROM planner.issue_link WHERE ref = %s AND NOT dropped", (ref,)).fetchone()
        self.held[ref] = found is not None
        moved = self.status.get(ref) != self.pickup
        self._at(ref, self.pickup)
        return Ready(MOVED if moved else THERE, SETTING)


def _tasked(refs: list[str], wait: bool = True) -> set[str]:
    """The refs whose link names a task, once the goal's pass that makes them has run (WAIT), or now."""
    deadline = time.monotonic() + (10 if wait else 0)
    while True:
        with db.connect(autocommit=True) as conn:
            rows = conn.execute(
                "SELECT ref FROM planner.issue_link WHERE task_id IS NOT NULL AND ref = ANY(%s)", (refs,)
            ).fetchall()
        if len(rows) == len(refs) or time.monotonic() > deadline:
            return {row[0] for row in rows}
        time.sleep(0.05)


@pytest.fixture
def muxxy(monkeypatch) -> Iterator[tuple[TestClient, Events, Pickup, FakeTasks]]:
    """The planner over a tracker with statuses, recording each move that did not happen on the retry list as it
    does once it serves, with what needs the operator fresh."""
    monkeypatch.delenv("MH_CONFIG_SOURCE", raising=False)
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    events, tracker, tasks, sizer = Events(), Pickup(), FakeTasks(), Sizer()
    tracker.sizer = sizer
    app = create_app(
        events,
        cast(Any, tracker),
        cast(Any, tasks),
        operator_keys={"op-key": OWNER},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
        sizer=sizer,
    )
    filings.install(events)
    try:
        with TestClient(app) as client, _connected(OWNER, "dave-gh"):
            yield client, events, tracker, tasks
    finally:
        filings.install(None)


# Complete, as a project with a pick-up status asks of every new issue (ready.incomplete).
COMPLETE = "Build it.\n\nPaths: src/a.py\n\n## Acceptance checks\n\n- make test"


def _approved(client, events, tasks, drafts: list[dict] | None = None, **fields) -> dict:
    goal = _feature(client, **fields)
    drafts = drafts or [draft("store", body=COMPLETE), draft("api", ("store",), body=COMPLETE)]
    _planned(client, events, tasks, goal, drafts)
    approved = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)
    assert approved.status_code == 200, approved.text
    return goal


def test_a_plans_issues_are_filed_through_the_builder_held_by_the_goal_moved_and_assigned(muxxy, monkeypatch):
    client, events, tracker, tasks = muxxy
    drafts = spied(monkeypatch)

    goal = _approved(client, events, tasks)

    refs = [issue.ref for issue in tracker.created]
    assert [d.key.split(":")[0] for d in drafts] == ["plan", "plan"] and len(refs) == 2
    assert tracker.status == dict.fromkeys(refs, PICKUP), "each ends in its project's pick-up status"
    assert tracker.held == dict.fromkeys(refs, True), "the goal held each before it was moved"
    assert tracker.assigned == dict.fromkeys(refs, "dave-gh")
    assert filings.unmoved(events, filings.WAITING) == [], "nothing waits on the retry list"
    shown = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert {i["ref"] for i in shown["issues"]} >= set(refs)


def test_an_epic_is_filed_through_the_builder_and_neither_moved_nor_assigned(muxxy, monkeypatch):
    client, events, tracker, tasks = muxxy
    drafts = spied(monkeypatch)

    _approved(client, events, tasks, create_epic=True)

    [epic] = tracker.epics
    assert drafts[0].epic and drafts[0].key.startswith("epic:")
    assert tracker.status[epic.ref] == "Draft" and epic.ref not in tracker.held, "never moved"
    assert epic.ref not in tracker.assigned and all(ref != epic.ref for ref, _ in tracker.assign_calls)
    assert tracker.parents == [epic.ref, epic.ref], "the plan's issues are filed under it"
    assert all(tracker.status[issue.ref] == PICKUP for issue in tracker.created)


def test_a_splits_parts_are_filed_through_the_builder_moved_and_assigned(muxxy, monkeypatch, split_by_hand):
    client, _, tracker, _ = muxxy
    goal = _goal(client)
    drafts = spied(monkeypatch)

    _, created = _split(client, goal, tracker, split_by_hand)

    assert [d.key.split(":")[0] for d in drafts] == ["split", "split"]
    assert {ref: tracker.status[ref] for ref in created} == dict.fromkeys(created, PICKUP)
    assert {ref: tracker.assigned.get(ref) for ref in created} == dict.fromkeys(created, "dave-gh")


def test_a_split_part_the_tracker_will_not_move_starts_no_task_in_draft(muxxy, split_by_hand):
    """A part is recorded on its goal before its move, and that record is no sign it is ready: while it is on the
    retry list, the goal leaves it in Draft. Once a recheck moves the parts, the goal takes them in."""
    client, events, tracker, _ = muxxy
    goal = _goal(client)
    tracker.refusal = REFUSAL

    _, created = _split(client, goal, tracker, split_by_hand)
    assert client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR).status_code == 200

    assert {tracker.status[ref] for ref in created} == {"Draft"}
    assert _tasked(created, wait=False) == set()
    tracker.refusal = ""
    assert set(asyncio.run(filings.recheck(tracker, events))) == set(created)
    assert client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR).status_code == 200
    assert created[0] in _tasked(created[:1]), "the first part runs; the last waits for it"


def test_a_goals_own_issue_is_filed_through_the_builder_held_before_its_move_and_assigned(muxxy, monkeypatch):
    client, events, tracker, _ = muxxy
    goal = _goal(client)
    drafts = spied(monkeypatch)
    with db.connect(autocommit=True) as conn:
        row = store.get(conn, goal["id"])

    ref = asyncio.run(
        goal_issue.file(row, tracker, events, REPO, f"base-fix:{uuid.uuid4()}", "Fix the base", "Fix it.", OWNER)
    )

    assert [d.key.split(":")[0] for d in drafts] == ["base-fix"]
    assert tracker.status[ref] == PICKUP and tracker.held[ref], "taken into the goal's plan before the move"
    assert tracker.assigned[ref] == "dave-gh", "assigned to the goal's person as it is filed"


def _asked_of(client, goal: dict, tasks, events) -> list[dict]:
    """What the goal's page asks its owner about its issues Muxxy could not move."""
    shown = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    written = asyncio.run(updates.write(shown, tasks, events, Writer()))
    return [n for n in written["needs_you"] if "not moved to the status its project needs" in n["what"]]


def _sysadmin_asked(client) -> set[str]:
    needs = client.get("/v1/needs", headers=OPERATOR).json()["needs"]
    return {n["ref"] for n in needs if n["action"] == "move_filed_issue"}


def _refused_then_rechecked(client, events, tracker, tasks, goal: dict, refs: list[str]) -> None:
    """Each ref the tracker refused to move: on the retry list, asked about on its goal's page and not in the
    sysadmin's list, with no task while it is in Draft, then gone from the page once a later recheck moves it."""
    waiting = {item["ref"]: item for item in filings.unmoved(events)}
    assert set(refs) <= set(waiting) and all(waiting[r]["state"] == filings.REFUSED for r in refs)
    [need] = _asked_of(client, goal, tasks, events)
    assert need["ref"] in refs and "Move the issue in Jira" in need["what"]
    assert not set(refs) & _sysadmin_asked(client), "an open goal holds them: its owner is asked"
    assert _tasked(refs, wait=False) == set()

    tracker.refusal = ""
    assert set(asyncio.run(filings.recheck(tracker, events))) == set(refs)

    assert {tracker.status[r] for r in refs} == {PICKUP}
    assert set(tracker.held) == set(refs), "each was held by its goal when it moved"
    assert _asked_of(client, goal, tasks, events) == []
    assert not set(refs) & {item["ref"] for item in filings.unmoved(events, filings.WAITING)}
    assert asyncio.run(filings.recheck(tracker, events)) == [], "nothing left to look at"


def test_a_plans_issue_the_tracker_will_not_move_is_retried_and_asked_about_on_its_goals_page(muxxy):
    """A goal that only plans waits, paused, with its issues where the tracker put them, and no task made."""
    client, events, tracker, tasks = muxxy
    tracker.refusal = REFUSAL

    goal = _approved(client, events, tasks, stops_after="plan")

    refs = [issue.ref for issue in tracker.created]
    assert client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()["status"] == "paused"
    _refused_then_rechecked(client, events, tracker, tasks, goal, refs)


def test_an_issue_the_tracker_will_not_move_starts_no_task_in_draft_and_gets_one_once_moved(muxxy):
    """The plan recorded the issue before its move, and that record is no sign it is ready: while the issue is on the
    retry list, the goal leaves it in Draft, so the retry list goes on trying. Taken in from Draft, it would start a
    task, and the retry list would stop. Once a recheck moves it, the goal takes it in."""
    client, events, tracker, tasks = muxxy
    tracker.refusal = REFUSAL

    goal = _approved(client, events, tasks)
    refs = [issue.ref for issue in tracker.created]
    assert client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR).status_code == 200

    _refused_then_rechecked(client, events, tracker, tasks, goal, refs)
    assert client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR).status_code == 200
    assert _tasked(refs) == set(refs)


def test_a_plan_where_the_project_names_no_pickup_status_files_nothing_and_the_project_is_listed_once(
    muxxy, monkeypatch, caplog
):
    """Nothing in such a project would ever be picked up, so the builder files nothing there and pays for nothing:
    the approval says where a sysadmin chooses one, and Needs you lists the project once."""
    client, events, tracker, tasks = muxxy
    goal = _feature(client)
    _planned(client, events, tasks, goal, [draft("store", body=COMPLETE), draft("api", ("store",), body=COMPLETE)])
    tracker.pickup = ""
    sent: list[int] = []
    monkeypatch.setattr(fallback, "_resend", lambda: sent.append(len(fallback.DEFAULTED)))

    with caplog.at_level(logging.WARNING, "meta_harness.planner"):
        refused = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)
        again = client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR)

    assert (refused.status_code, refused.json()["error"]) == (422, "NoPickupStatus")
    assert NO_PICKUP.said in refused.json()["detail"] and again.status_code == 422
    assert tracker.created == [] and tracker.epics == []
    assert [name for name in fallback.DEFAULTED if name.startswith("trackers.")] == [SETTING]
    assert sent == [len(fallback.DEFAULTED)], "the project is listed once"
    said = [r for r in caplog.records if "Muxxy found a project with no pick-up status" in r.getMessage()]
    assert len(said) == 1 and NO_PICKUP.said in said[0].getMessage()
    assert filings.unmoved(events, filings.WAITING) == [], "nothing was filed, so nothing waits to move"


def test_the_builder_checks_the_pickup_state_before_it_files_or_pays_for_anything(muxxy, monkeypatch):
    _, events, tracker, _ = muxxy
    tracker.pickup = ""
    began: list[str] = []
    once = filings.once

    async def recorded(key, *args, **kwargs):
        began.append(key)
        return await once(key, *args, **kwargs)

    # Every filing, with what it drafts and sizes, begins here (filings.once).
    monkeypatch.setattr(filings, "once", recorded)

    with pytest.raises(NoPickupStatus, match="has no pick-up status") as refused:
        asyncio.run(issue_builder.write(_draft(), tracker, events))

    assert refused.value.fix_at == "config:trackers" and refused.value.kind == "setting"
    assert tracker.created == [] and began == [], "nothing filed, drafted or sized"


def test_a_tracker_with_no_statuses_still_gets_its_issue_written_open(muxxy):
    """A goal's base fix on Muxxy's own tracker, or a GitHub issue: open is ready, so the builder files it."""
    from .test_planning import GitHubIssues

    _, events, _, _ = muxxy
    tracker = GitHubIssues()
    assert asyncio.run(tracker.ready_status()) == tracker_base.Pickup(NO_STATUS)
    written = asyncio.run(issue_builder.write(_draft(), tracker, events))

    [issue] = written.issues
    assert [made.ref for made in tracker.created] == [issue.ref] and issue.state == "open"


class Failing(Pickup):
    """A tracker whose every step after the issue exists fails in a way no tracker means to."""

    async def make_ready(self, ref: str) -> Ready:
        raise KeyError("fields")

    async def assign(self, ref, person):
        raise RuntimeError("the adapter broke")


def _draft(**fields) -> issue_builder.Draft:
    return issue_builder.Draft(f"test:{uuid.uuid4()}", REPO, "Fix the build", "Fix it.", ("mh:test",), **fields)


def test_nothing_raises_once_the_issue_exists_and_each_failure_is_returned(muxxy):
    _, events, _, _ = muxxy
    tracker = Failing()

    written = asyncio.run(issue_builder.write(_draft(assignee="ana"), tracker, events))

    [issue], [settled] = written.issues, written.settled
    assert [made.ref for made in tracker.created] == [issue.ref]
    assert isinstance(settled.moved, KeyError) and isinstance(settled.assigned, RuntimeError)
    [waiting] = filings.unmoved(events)
    assert (waiting["ref"], waiting["state"]) == (issue.ref, filings.UNTRIED), "tried again later"


def test_a_goals_issue_whose_person_the_tracker_breaks_on_is_still_filed_and_reported(muxxy):
    client, events, _, _ = muxxy
    goal = _goal(client)
    tracker = Failing()

    written = asyncio.run(issue_builder.write(_draft(goal_id=goal["id"], goal=goal), tracker, events))

    [issue], [settled] = written.issues, written.settled
    assert settled.assigned is None, "a goal's person is assigned apart, and reported"
    assert [p["ref"] for t, p in events.events if t == "issue_not_assigned"] == [issue.ref]
