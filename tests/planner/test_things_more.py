"""The newest issues, plan reviews, document reviews, updates and deploys, as Muxxy is given them
(planner/things_more.py), over the planner's own reads and the event service's and the task service's own access rules."""

import dataclasses
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

import goal_rows
import read_only
from meta_harness import ai, db, errors, remote, said, work
from meta_harness.events.client import EventClient, new_event
from meta_harness.events.service import create_app as events_app
from meta_harness.planner import (
    document_review,
    muxxy_devs,
    plan_review,
    store,
    talk_api,
    talk_tools,
    things,
    things_events,
    things_more,
    updates,
)
from meta_harness.planner.service import create_app
from meta_harness.tasks import service as task_service
from meta_harness.tasks.client import TaskClient

from .test_planner import _no_title, migrated, registry  # noqa: F401
from .test_planning import WritingTracker

pytestmark = pytest.mark.db

REPO = "davecthomas/meta-harness"
KEY = {"Authorization": "Bearer key"}
KINDS = ("issue", "plan_review", "document_review", "update", "deploy")


class World:
    """A planner over the real event and task services, and the reads its conversations are given."""

    def __init__(self, client: TestClient, events: EventClient, tasks: TaskClient, reads: talk_tools.Reads) -> None:
        self.client, self.events, self.tasks, self.reads = client, events, tasks, reads
        self.ana, self.bo = (f"{name}-{uuid.uuid4().hex[:6]}@example.com" for name in ("ana", "bo"))

    def goal(self, title: str, owner: str = "", status: str = "active") -> str:
        with db.connect(autocommit=True) as conn:
            return goal_rows.insert(conn, owner or self.ana, title=title, status=status)

    def look(self, kind: str, most: int = 8, role: str = "user", **of: str) -> dict[str, Any]:
        """What a conversation of Ana's is given of a kind. role: hers."""
        session = talk_tools.Session(self.tasks, self.events, self.reads, zone="UTC")

        async def asked() -> dict[str, Any]:
            with work.Work.as_user(self.ana, role).run():
                return await things.look(session, kind, most=most, **of)

        return self.client.portal.call(asked)  # type: ignore[union-attr]

    def record(self, event_type: str, at: str, payload: dict[str, Any], **fields: Any) -> None:
        self.events.append([new_event(event_type, "planner", payload, time_utc=at, **fields)])


@pytest.fixture
def world(migrated, registry, monkeypatch) -> Iterator[World]:  # noqa: F811
    given: list[talk_tools.Reads] = []
    register = talk_api.register

    def kept(*args: Any, **how: Any) -> None:
        given.append(next(one for one in args if isinstance(one, talk_tools.Reads)))
        register(*args, **how)

    monkeypatch.setattr(talk_api, "register", kept)
    with TestClient(events_app(service_keys={"key": "planner"}), headers=KEY) as at_events:
        reader, tasks = EventClient(base_url="http://events.test"), TaskClient("http://tasks.test", "key")
        reader.http = remote.SyncRemote("events", at_events)
        serving = task_service.create_app(reader, caller_keys={}, service_keys={"key": "planner"})
        with TestClient(serving, headers=KEY) as at_tasks:
            tasks.http = remote.SyncRemote("tasks", at_tasks)
            app = create_app(
                reader, WritingTracker(), tasks, operator_keys={"op-key": "dave"}, service_keys={}, sweep_seconds=0,
                titler=_no_title,
            )  # fmt: skip
            try:
                with TestClient(app) as client:
                    yield World(client, reader, tasks, given[-1])
            finally:
                reader.close()


def _issue(world: World, goal: str, at: str, number: int = 1) -> str:
    """An issue of the goal that closed at this time. Returns its ref."""
    ref = f"jira:VL-{uuid.uuid4().int % 10**9}"
    with db.connect(autocommit=True) as conn:
        store.save_link(conn, ref, goal, REPO, "closed", [], title=f"Issue {number}")
        conn.execute("UPDATE planner.issue_link SET last_seen_at = %s WHERE ref = %s", (at, ref))
    world.record("issue_added", at, {"ref": ref, "goal_id": goal}, tags={"goal_id": goal})
    return ref


def _finding(status: str = "open") -> dict[str, Any]:
    return {"id": uuid.uuid4().hex[:6], "severity": "blocking", "says": "It names no test.", "status": status}


def _review(noun: str, versions: Callable[[int], Any]) -> Callable[..., None]:
    """Writes a finished review of a goal's plan or document, with one problem for each round so far."""

    def write(world: World, goal: str, at: str, number: int = 1) -> None:
        findings = [_finding() for _ in range(number)]
        with db.connect(autocommit=True) as conn:
            conn.execute(
                f"INSERT INTO planner.{noun}_review (goal_id, version, round, task_id, reviewer, state, findings) "
                "VALUES (%s, %s, %s, 't-1', 'a:b', 'done', %s)",
                (goal, versions(number), number, Jsonb(findings)),
            )
        world.record(
            f"{noun}_review_finished",
            at,
            {"goal_id": goal, "version": versions(number), "round": number, "state": "done",
             "findings": number, "blocking": number},
            tags={"goal_id": goal},
        )  # fmt: skip

    return write


def _edited(world: World, goal: str) -> None:
    """Version 2 of the goal's plan, which a person made, so another run of reviews starts at it."""
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO planner.plan (goal_id, version, source, created_by, summary, drafts) "
            "VALUES (%s, 2, 'edited', %s, '', '[]')",
            (goal, world.ana),
        )


def _update(world: World, goal: str, at: str, number: int = 1) -> None:
    saved = updates._save(goal, f"d{number}", updates.Written(headline=f"Headline {number}.", body="More."))
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal_update SET created_at = %s WHERE goal_id = %s AND number = %s",
                     (at, goal, number))  # fmt: skip
    world.record(
        "goal_update_written", at, {"goal_id": goal, "number": saved["number"], "model": "m", "usd_cost": "0"},
        tags={"goal_id": goal},
    )  # fmt: skip


def _task(goal: str, number: int, ref: str = "", status: str = "closed", at: str = "2026-12-30T10:00:00+00:00") -> str:
    """A task of the goal, as its service keeps it, on one of the goal's issues when `ref` names it. at: when its
    status last changed. Returns its id."""
    task = f"t-{uuid.uuid4().hex[:12]}"
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "INSERT INTO tasks.task (id, caller, external_ref, repo, task_type, goal_id, priority, title, description, "
            "acceptance_checks, status, status_changed_at) VALUES "
            "(%s, 'planner', %s, %s, 'bug', %s, 0, %s, 'Do it.', '[]', %s, %s)",
            (task, ref or f"ref-{task}", REPO, goal, f"Change {number}", status, at),
        )
        if ref:
            conn.execute("UPDATE planner.issue_link SET task_id = %s WHERE ref = %s", (task, ref))
    return task


def _merge(world: World, goal: str, at: str, number: int = 1, live: bool | None = True) -> str:
    """A merge of the goal's repo and what its deploy job said. Returns its task's id."""
    task = _task(goal, number)
    said_live = {} if live is None else {"deploy_check": "deploy", "live": live}
    payload = {"merge_sha": uuid.uuid4().hex, "state": "passed", "failed": [], "round": 1, **said_live}
    world.record("merge_checks", at, payload, task_id=task, schema_version=2)
    return task


MAKES: dict[str, Callable[..., Any]] = {
    "issue": _issue,
    "plan_review": _review("plan", lambda number: number),
    "document_review": _review("document", lambda number: f"v{number}"),
    "update": _update,
    "deploy": _merge,
}
# What one thing of each kind is called and says, and the page that shows it.
ONE = {
    "issue": (": Issue 1", "Done", "goal.work"),
    "plan_review": (
        "Review of plan version 1 for Newer",
        "The plan review found 1 problem: 0 fixed, 1 open.",
        "goal.plan",
    ),
    "document_review": (
        "Document review 1 for Newer",
        "The review found 1 problem: 1 that blocks, 0 suggestions, 0 fixed.",
        "goal.overview",
    ),
    "update": ("Update 1 on Newer", "Headline 1.", "goal.overview"),
    "deploy": ("Change 1", f"Its pull request merged and went live in {REPO}.", "page:/repos"),
}


@pytest.mark.parametrize("kind", KINDS)
def test_a_person_is_told_what_their_page_shows_and_nothing_of_another_persons_goal(world, kind):
    mine, other = world.goal("Newer", status="met"), world.goal("Older")
    MAKES[kind](world, mine, "2026-12-31T16:57:00+00:00")
    MAKES[kind](world, world.goal("Theirs", owner=world.bo), "2027-01-01T09:00:00+00:00")

    told = world.look(kind)

    name, says, page = ONE[kind]
    [one] = told["things"]
    assert one["name"].endswith(name) and (one["says"], one["goal"], one["page"]) == (says, "Newer", page)
    assert "4:57" in one["when"] and told["more"] is False
    # Asked of one goal, it gives that goal's alone.
    assert world.look(kind, goal=mine) == told and world.look(kind, goal=other)["things"] == []


@pytest.mark.parametrize("kind", KINDS)
def test_nothing_of_a_deleted_goal_is_given(world, kind):
    goal = world.goal("Deleted", status="canceled")
    MAKES[kind](world, goal, "2026-12-30T10:00:00+00:00")
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET deleted_at = now() WHERE id = %s", (goal,))
    assert world.look(kind)["things"] == []
    assert world.look(kind, goal=goal)["things"] == []


def test_an_update_is_its_saved_headline_and_reading_one_asks_no_model_and_writes_none(world, monkeypatch):
    def asked(*args: Any, **how: Any) -> None:
        raise AssertionError("reading an update asked a model")

    monkeypatch.setattr(ai, "ask", asked)
    monkeypatch.setattr(updates, "write", asked)
    # The goal moved since: its digest is no longer the one the update was written for.
    goal = world.goal("Exports")
    for number in (1, 2, 3):
        _update(world, goal, f"2026-12-30T1{number}:00:00+00:00", number)
    saved = updates.latest(goal)
    told = world.look("update", goal=goal, most=2)
    assert [one["says"] for one in told["things"]] == [row["headline"] for row in saved[:2]]
    assert [one["name"] for one in told["things"]] == ["Update 3 on Exports", "Update 2 on Exports"]
    assert told["more"] is True and updates.latest(goal) == saved


def test_a_person_who_reads_a_goal_and_not_its_spend_is_told_its_updates(world, monkeypatch):
    """A Muxxy dev reads another dev's goal on Muxxy's own repo, and its spend stays its owner's. An update's event
    carries what the update cost, so the event service sends them none."""
    monkeypatch.setattr(muxxy_devs, "own_repo", lambda: REPO)
    goal = world.goal("Team", owner=read_only.person("muxxy_dev"))
    _update(world, goal, "2026-12-30T10:00:00+00:00")
    with work.Work.as_user(world.ana, "muxxy_dev").run():
        assert world.events.read(0, 10, event_type="goal_update_written", goal_id=goal)["events"] == []
    told = world.look("update", goal=goal, role="muxxy_dev")
    assert [one["says"] for one in told["things"]] == ["Headline 1."]
    assert world.look("update", goal=goal)["things"] == []


@pytest.mark.parametrize(("kind", "page"), [("plan_review", plan_review), ("document_review", document_review)])
def test_a_review_says_its_stored_rows_line_and_an_earlier_version_says_its_own(world, monkeypatch, kind, page):
    monkeypatch.setattr(document_review, "shown_chars", lambda: 1000)
    goal = world.goal("Exports")
    MAKES[kind](world, goal, "2026-12-30T10:00:00+00:00", 1)
    MAKES[kind](world, goal, "2026-12-30T11:00:00+00:00", 2)
    newest, first = world.look(kind, goal=goal)["things"]
    shown = page.current(goal)
    assert newest["says"] == shown["says"] and "found 3 problems" in newest["says"]
    assert "found 1 problem" in first["says"]


def test_a_plan_review_from_before_a_persons_edit_still_says_what_it_found(world):
    """A person's edit starts another run of reviews, and the Plan tab then shows none until one runs."""
    goal = world.goal("Exports")
    MAKES["plan_review"](world, goal, "2026-12-30T10:00:00+00:00", 1)
    _edited(world, goal)
    assert plan_review.current(goal) is None
    assert [one["says"] for one in world.look("plan_review", goal=goal)["things"]] == [ONE["plan_review"][1]]


def test_a_review_asked_for_again_after_a_persons_edit_says_its_own_run_alone(world):
    """The review keeps its one row and becomes round 2, so its run holds no round 1."""
    goal = world.goal("Exports")
    for number in (1, 2):
        MAKES["plan_review"](world, goal, f"2026-12-30T1{number}:00:00+00:00", number)
    _edited(world, goal)
    shown = plan_review.current(goal)
    again, earlier = world.look("plan_review", goal=goal)["things"]
    assert again["says"] == shown["says"] and "found 2 problems" in again["says"]
    assert "found 1 problem" in earlier["says"]


def test_a_version_reviewed_twice_is_given_once(world):
    goal = world.goal("Exports")
    MAKES["document_review"](world, goal, "2026-12-30T10:00:00+00:00", 1)
    again = {"goal_id": goal, "version": "v1", "round": 2, "state": "done", "findings": 1, "blocking": 1}
    world.record("document_review_finished", "2026-12-31T10:00:00+00:00", again, tags={"goal_id": goal})
    assert [one["name"] for one in world.look("document_review", goal=goal)["things"]] == [
        "Document review 2 for Exports"
    ]


def test_only_a_merge_that_went_live_is_a_deploy_however_many_merges_came_after_it(world, monkeypatch):
    monkeypatch.setattr(things_more, "PAGE", 2)
    goal = world.goal("Exports")
    live = _merge(world, goal, "2026-12-30T10:00:00+00:00", 1)
    others = [_merge(world, goal, f"2026-12-30T1{n}:00:00+00:00", n, live=None if n % 2 else False) for n in (2, 3, 4)]
    told = world.look("deploy")
    assert [(one["name"], one["says"]) for one in told["things"]] == [("Change 1", said.went_live(REPO))]
    assert len(world.look("deploy", task=live)["things"]) == 1
    assert world.look("deploy", task=others[0])["things"] == []
    # A search that stopped with merges still unread found none, and says that there may be one.
    monkeypatch.setattr(things_more, "PAGES", 1)
    told = world.look("deploy")
    assert told["things"] == [] and told["more"] is True


def test_an_issue_says_what_its_card_says_and_a_tasks_issue_is_the_one_it_works_on(world):
    goal = world.goal("Exports")
    done, waiting = (_issue(world, goal, f"2026-12-30T1{n}:00:00+00:00", n) for n in (1, 2))
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET state = 'open' WHERE ref = %s", (waiting,))
    task = _task(goal, 2, waiting, "running", "2026-12-31T10:00:00+00:00")

    async def served() -> dict[str, Any]:
        return await world.reads.issues(goal)

    cards = {row["ref"]: row["says"] for row in world.client.portal.call(served)["issues"]}
    told = world.look("issue", goal=goal)["things"]
    assert [one["says"] for one in told] == [cards[waiting], cards[done]] == ["Running now", "Done"]
    assert told[0]["name"] == f"{waiting.removeprefix('jira:')}: Issue 2"
    assert [one["says"] for one in world.look("issue", task=task)["things"]] == ["Running now"]


def test_with_no_goal_named_the_issues_of_the_goals_started_last_are_read_and_the_answer_says_there_may_be_more(
    world, monkeypatch
):
    """A read of a goal's issues costs several calls, so an answer about every goal reads a set number of them."""
    monkeypatch.setattr(things_more, "GOALS", 2)
    old, many, one = world.goal("Old"), world.goal("Many"), world.goal("One")
    _issue(world, old, "2026-12-31T12:00:00+00:00", 9)
    _issue(world, many, "2026-12-28T10:00:00+00:00", 1)
    _issue(world, one, "2026-12-30T10:00:00+00:00", 3)
    _issue(world, many, "2026-12-31T10:00:00+00:00", 4)
    read: list[str] = []
    of_goal = world.reads.issues

    def noted(goal_id: str) -> Any:
        read.append(goal_id)
        return of_goal(goal_id)

    world.reads = dataclasses.replace(world.reads, issues=noted)
    told = world.look("issue")
    assert [thing["name"].partition(": ")[2] for thing in told["things"]] == ["Issue 4", "Issue 3", "Issue 1"]
    assert told["more"] is True and read == [one, many]
    # A goal named is read whole, however many the person has.
    assert [world.look("issue", goal=goal)["more"] for goal in (old, many)] == [False, False]
    for title in ("Empty", "Empty too"):
        world.goal(title)
    told = world.look("issue")
    assert told["things"] == [] and told["more"] is True


def test_an_issue_whose_task_just_changed_is_newer_than_one_picked_up_since(world):
    moved, since = world.goal("Moved"), world.goal("Since")
    _issue(world, since, "2026-12-30T10:00:00+00:00", 2)
    _task(moved, 1, _issue(world, moved, "2026-12-01T10:00:00+00:00", 1), at="2026-12-31T10:00:00+00:00")
    assert [one["goal"] for one in world.look("issue", most=1)["things"]] == ["Moved"]


def test_a_conversation_given_no_way_to_read_issues_says_so(world):
    goal = world.goal("Exports")
    world.reads = dataclasses.replace(world.reads, issues=None)
    with pytest.raises(errors.Fault, match="no way to read issues"):
        world.look("issue", goal=goal)


def test_the_newest_events_can_be_read_on_from_a_page(world):
    goal = world.goal("Exports")
    for number in (1, 2, 3):
        _update(world, goal, f"2026-12-30T1{number}:00:00+00:00", number)

    async def pages() -> list[list[int]]:
        found, before = [], things_events.NEWEST
        for _ in range(2):
            page = await things_events.newest(world, ("goal_update_written",), goal=goal, most=2, before=before)
            found.append([event["payload"]["number"] for event in page])
            before = page[-1]["position"]
        return found

    assert world.client.portal.call(pages) == [[3, 2], [1]]
