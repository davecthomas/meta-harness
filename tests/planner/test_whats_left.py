"""What a goal leaves for later: its follow-ups and the issues it left, in its next-steps read, with no model call,
and whatever the tracker or the suggestions do (docs/technical-design.md, "What's left")."""

import threading

import pytest
from fastapi.testclient import TestClient

from meta_harness import db, spend, work
from meta_harness.planner import follow_ups, plans, planning, store, whats_left
from meta_harness.tasks.client import TaskApiError
from meta_harness.trackers.base import TrackerError

from .test_narratives import set_status
from .test_next_steps import Writer, _read, facts_of
from .test_planner import (  # noqa: F401 - the fixtures these tests run on
    OPERATOR,
    REPO,
    Events,
    FakeTasks,
    _goal,
    _label,
    _no_title,
    _number,
    _sweep,
    migrated,
    registry,
)
from .test_planning import WritingTracker, _feature

import advanced_values

pytestmark = pytest.mark.db

PR = f"https://github.com/{REPO}/pull/71"
LATER = f"https://github.com/{REPO}/pull/72"
CHECK = "The finding on `app.py` line 3 no longer applies."


class Tracker(WritingTracker):
    """A tracker that stops answering for the refs in `down`, or for every ref once `down` is True."""

    def __init__(self) -> None:
        super().__init__()
        self.down: bool | set[str] = False
        self.reads: list[str] = []

    async def read(self, ref):
        self.reads.append(ref)
        if self.down is True or (self.down and ref in self.down):
            raise TrackerError("503 Service Unavailable")
        return await super().read(ref)


@pytest.fixture
def world(monkeypatch):
    from meta_harness.planner.service import create_app

    advanced_values.given(monkeypatch, narratives_max_usd="1.00")
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE planner.narrative_spend")
    events, tracker, tasks, writer = Events(), Tracker(), FakeTasks(), Writer()
    app = create_app(
        events,
        tracker,
        tasks,
        operator_keys={"op-key": "dave"},
        service_keys={},
        sweep_seconds=0,
        titler=_no_title,
        next_steps_writer=writer,
    )
    with TestClient(app) as client:
        yield client, events, tracker, tasks, writer


def _issue(tracker: Tracker, title: str = "Follow-ups from: Add exports", state: str = "open", status: str = "") -> str:
    """A follow-up issue as Muxxy files it: its findings, then their acceptance checks."""
    body = f"The review of {PR} left these findings as follow-ups.\n\n## Acceptance checks\n\n- {CHECK}\n"
    ref = tracker.add(REPO, _number(), body=body, labels=[], state=state, title=title)
    tracker.issues[ref].status = status
    return ref


def _went_on(events: Events, kind: str, goal: dict, ref: str, pr_url: str = PR, findings: int = 2) -> None:
    """The record Muxxy writes when a merged pull request's findings went on the issue at REF (follow_ups._record)."""
    link = {"ref": f"github:{REPO}#1", "task_id": "t-merged"}
    follow_ups._record(events, kind, goal, link, ref, pr_url, findings)


def _shown(client: TestClient, goal: dict, write: bool = False) -> dict:
    answer = _read(client, goal["id"], "" if write else "?write=false")
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_a_goal_whose_merged_pull_request_left_follow_ups_lists_each_ones_ref_title_status_and_pull_request(world):
    client, events, tracker, _, writer = world
    goal = _feature(client)
    set_status(goal["id"], "met")
    ref = _issue(tracker, status="Ready for Development")
    _went_on(events, follow_ups.FILED, goal, ref)

    shown = _shown(client, goal)

    assert shown["follow_ups"] == [
        {
            "ref": ref,
            "title": "Follow-ups from: Add exports",
            "status": "Ready for Development",
            "closed": False,
            "pull_requests": [{"url": PR, "findings": 2}],
            "repos": [REPO],
            "checks": [CHECK],
            "held_by": None,
            "can_start": True,
            "why_not": "",
            "goal": None,
            "unread": "",
        }
    ]
    assert shown["unread"] == "" and writer.calls == [], "no model call"
    # What starting a goal costs is the Change goal page's figure, beside the budget the read already had.
    assert shown["planning_usd"] == str(planning.settings()["max_usd"]) and shown["budget_usd"] == "100.00"


def test_a_closed_follow_up_shows_as_done_and_one_another_goal_holds_names_that_goal_and_cannot_be_started(world):
    client, events, tracker, _, _ = world
    goal, other = _feature(client), _feature(client, statement="Take the follow-up in")
    done, held = _issue(tracker, state="closed", status="Done"), _issue(tracker)
    _went_on(events, follow_ups.FILED, goal, done)
    _went_on(events, follow_ups.FILED, goal, held)
    with db.connect(autocommit=True) as conn:
        store.add_refs(conn, other["id"], [(held, REPO)])

    by_ref = {item["ref"]: item for item in _shown(client, goal)["follow_ups"]}

    assert (by_ref[done]["closed"], by_ref[done]["status"]) == (True, "Done")
    assert (by_ref[done]["can_start"], by_ref[done]["why_not"]) == (False, whats_left.CLOSED)
    assert by_ref[held]["held_by"] == {"id": other["id"], "title": "Take the follow-up in"}
    assert (by_ref[held]["can_start"], by_ref[held]["why_not"]) == (False, whats_left.HELD)


def test_a_finding_added_to_an_open_follow_up_as_a_comment_lists_that_follow_up_on_the_goal(world):
    """Muxxy adds a finding raised again to the open follow-up that holds it (follow_ups_added). The goal lists that
    issue, once, with each pull request whose findings went on it."""
    client, events, tracker, _, _ = world
    goal = _feature(client)
    filed, another = _issue(tracker), _issue(tracker, title="Follow-ups from: Fix exports")
    _went_on(events, follow_ups.FILED, goal, filed)
    _went_on(events, follow_ups.ADDED, goal, filed, LATER, 1)
    _went_on(events, follow_ups.ADDED, goal, another, LATER, 1)

    listed = _shown(client, goal)["follow_ups"]

    assert [(item["ref"], item["pull_requests"]) for item in listed] == [
        (filed, [{"url": PR, "findings": 2}, {"url": LATER, "findings": 1}]),
        (another, [{"url": LATER, "findings": 1}]),
    ]


def test_a_running_goals_read_has_its_follow_ups_and_no_left_issues_and_an_ended_one_has_both(world):
    client, events, tracker, _, _ = world
    label = _label()
    goal = _goal(client, label)
    open_issue = tracker.add(REPO, _number(), labels=[label], title="Make the export faster")
    _sweep(client, goal)
    follow_up = _issue(tracker)
    _went_on(events, follow_ups.FILED, goal, follow_up)

    running = _shown(client, goal)
    assert [item["ref"] for item in running["follow_ups"]] == [follow_up]
    assert running["left"] == [], "a running goal still holds its issues"

    set_status(goal["id"], "canceled")
    ended = _shown(client, goal)

    assert [item["ref"] for item in ended["follow_ups"]] == [follow_up]
    [left] = ended["left"]
    assert (left["ref"], left["title"], left["suggested"]) == (open_issue, "Make the export faster", None)
    assert left["why"]["text"] == "Its task did not finish before the goal ended."
    assert (left["can_start"], left["why_not"], left["can_close"]) == (True, "", False), "the goal did not create it"


def test_an_ended_goal_leaves_out_a_split_issue_whose_parts_run_in_its_place_and_lists_its_parts(world):
    """The goal's Board draws no card for the split issue, since its parts do its work (board.counts). A goal
    started from it would take on that whole work again, beside its parts."""
    client, _, tracker, _, _ = world
    label = _label()
    goal = _goal(client, label)
    whole = tracker.add(REPO, _number(), labels=[label], title="Rework the export")
    part = tracker.add(REPO, _number(), labels=[label], title="Rework the export: the CSV writer")
    _sweep(client, goal)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.issue_link SET split_into = %s WHERE ref = %s", ([part], whole))

    set_status(goal["id"], "canceled")

    assert [item["ref"] for item in _shown(client, goal)["left"]] == [part]


def test_with_the_tracker_down_each_follow_up_shows_its_ref_pull_request_and_findings_and_says_why(world):
    client, events, tracker, _, _ = world
    goal = _feature(client)
    unread, read = _issue(tracker), _issue(tracker, title="Follow-ups from: Fix exports")
    _went_on(events, follow_ups.FILED, goal, unread, findings=3)
    _went_on(events, follow_ups.FILED, goal, read)
    tracker.down = {unread}

    listed = {item["ref"]: item for item in _shown(client, goal)["follow_ups"]}

    assert listed[unread] == {
        "ref": unread,
        "title": "",
        "status": "",
        "closed": None,
        "pull_requests": [{"url": PR, "findings": 3}],
        "repos": [],
        "checks": [],
        "held_by": None,
        "can_start": False,
        "why_not": whats_left.ISSUE_UNREAD,
        "goal": None,
        "unread": whats_left.UNREAD,
    }
    assert listed[read]["title"] == "Follow-ups from: Fix exports" and listed[read]["unread"] == "", "the rest show"
    assert listed[read]["can_start"] is True


def test_a_page_that_reads_again_reads_each_follow_up_from_the_tracker_once(world):
    """The page reads every few seconds while the planner writes suggestions: each follow-up's read is kept."""
    client, events, tracker, _, _ = world
    goal = _feature(client)
    ref = _issue(tracker)
    _went_on(events, follow_ups.FILED, goal, ref)

    for _ in range(3):
        assert [item["title"] for item in _shown(client, goal)["follow_ups"]] == ["Follow-ups from: Add exports"]

    assert tracker.reads.count(ref) == 1


def test_with_suggestions_failed_over_their_limit_or_off_the_read_still_has_the_follow_ups_and_the_left_issues(
    world, monkeypatch
):
    client, events, tracker, _, writer = world
    label = _label()
    goal = _goal(client, label)
    tracker.add(REPO, _number(), labels=[label])
    _sweep(client, goal)
    _went_on(events, follow_ups.FILED, goal, _issue(tracker))
    set_status(goal["id"], "met")
    writer.fails = True

    def has_both(answer: dict) -> bool:
        return len(answer["follow_ups"]) == 1 and len(answer["left"]) == 1 and answer["steps"] == []

    failed = _shown(client, goal, write=True)
    assert has_both(failed) and failed["why"] == "they couldn't be written just now. Open this again in a minute"
    assert failed["stale"] is False and failed["writing"] is False

    spend.record(work.Work.for_deployment("a test"), "narratives", "5")
    over = _shown(client, goal, write=True)
    assert has_both(over) and "A sysadmin can raise Daily cap on narratives and What's left suggestions" in over["why"]
    assert over["fix_field"] == "narratives_max_usd"

    advanced_values.given(monkeypatch, narratives_enabled=False)
    off = _shown(client, goal, write=True)
    assert has_both(off) and off["why"].startswith("suggestions are off") and off["enabled"] is False
    assert "A sysadmin can turn on Narratives and What's left suggestions" in off["why"]
    assert off["fix_field"] == "narratives_enabled"
    assert writer.calls == []


@pytest.mark.overlapping
def test_the_follow_ups_and_the_left_issues_are_in_the_read_while_the_planner_is_still_writing_the_suggestions(world):
    client, events, tracker, _, writer = world
    label = _label()
    goal = _goal(client, label)
    tracker.add(REPO, _number(), labels=[label])
    _sweep(client, goal)
    _went_on(events, follow_ups.FILED, goal, _issue(tracker))
    set_status(goal["id"], "met")
    writer.held = threading.Event()

    first = client.get(f"/v1/goals/{goal['id']}/next-steps", headers=OPERATOR).json()

    assert first["writing"] is True and first["steps"] == []
    assert len(first["follow_ups"]) == 1 and len(first["left"]) == 1
    writer.held.set()
    assert len(_shown(client, goal, write=True)["steps"]) == 2


def test_a_left_issue_whose_pull_request_is_open_cannot_be_started_or_closed(world, monkeypatch):
    """A new goal would take over the old goal's task. The left-open list leaves it out by the same rule, and lists
    the rest of what Close as not planned closes."""
    client, _, tracker, tasks, _ = world
    label = _label()
    goal = _goal(client, label)
    signed = f"Provenance: meta-harness 0.138.0; kind issue; goal {goal['id']}; task t-1; by dave"
    pending = tracker.add(REPO, _number(), body=f"Do one thing.\n\n{signed}", labels=[label], title="One")
    plain = tracker.add(REPO, _number(), body=f"Do another.\n\n{signed}", labels=[label], title="Another")
    _sweep(client, goal)
    by_ref = {task["external_ref"]: task for task in tasks.tasks.values()}
    by_ref[pending].update(status="ready", pr_url=f"https://github.com/{REPO}/pull/9")
    set_status(goal["id"], "canceled")

    left = {item["ref"]: item for item in _shown(client, goal)["left"]}

    assert (left[pending]["can_start"], left[pending]["why_not"]) == (False, whats_left.PULL_OPEN)
    assert left[pending]["can_close"] is False
    assert (left[plain]["can_start"], left[plain]["can_close"]) == (True, True)
    listed = client.get(f"/v1/goals/{goal['id']}/left-open", headers=OPERATOR).json()["issues"]
    assert listed == [{key: left[plain][key] for key in ("ref", "title", "why", "suggested")}]

    def down(*args, **kwargs):
        raise TaskApiError(503, "the task service did not answer")

    monkeypatch.setattr(tasks, "list", down)
    unsure = {item["ref"]: item for item in _shown(client, goal)["left"]}
    assert {item["why_not"] for item in unsure.values()} == {whats_left.TASKS_UNREAD}
    assert not any(item["can_start"] or item["can_close"] for item in unsure.values())


def test_a_follow_up_list_the_event_service_cannot_read_says_so_and_the_read_still_answers(world, monkeypatch):
    from meta_harness import remote

    client, events, _, _, _ = world
    goal = _feature(client)

    def down(*args, **kwargs):
        raise remote.Unreachable("events", "connection refused")

    monkeypatch.setattr(events, "read", down)
    shown = _shown(client, goal)

    assert (shown["follow_ups"], shown["unread"]) == ([], whats_left.FOLLOW_UPS_UNREAD)


def test_the_facts_the_planner_writes_the_suggestions_from_include_the_follow_ups_and_the_left_issues(world):
    client, events, tracker, _, writer = world
    label = _label()
    goal = _goal(client, label)
    left = tracker.add(REPO, _number(), labels=[label], title="Make the export faster")
    _sweep(client, goal)
    follow_up = _issue(tracker, status="Ready for Development")
    _went_on(events, follow_ups.FILED, goal, follow_up)
    set_status(goal["id"], "canceled")

    _shown(client, goal, write=True)

    [(told, prompt)] = writer.calls
    facts = facts_of(prompt)
    assert facts["follow_ups"] == [
        {
            "ref": follow_up,
            "title": "Follow-ups from: Add exports",
            "status": "Ready for Development",
            "closed": False,
            "pull_requests": [PR],
        }
    ]
    assert facts["left_issues"] == [
        {"ref": left, "title": "Make the export faster", "reason": "Its task did not finish before the goal ended."}
    ]
    # The prompt names them as the facts do, and asks for no work they cover.
    assert all(f"`{key}`" in told.text for key in ("follow_ups", "left_issues", "goal.repos"))
    assert "suggest no work that a follow-up, a left issue" in told.text


def test_a_follow_up_filed_after_the_suggestions_were_written_writes_them_again_and_a_read_again_does_not(world):
    """A sweep marks a goal met before it files the last pull request's follow-ups, so the planner can write the
    suggestions in between. They are written again once it files them, or adds another pull request's findings."""
    client, events, tracker, _, writer = world
    goal = _feature(client)
    set_status(goal["id"], "met")
    _shown(client, goal, write=True)
    _shown(client, goal, write=True)
    assert len(writer.calls) == 1

    ref = _issue(tracker)
    _went_on(events, follow_ups.FILED, goal, ref)
    _shown(client, goal, write=True)
    _shown(client, goal, write=True)

    assert len(writer.calls) == 2 and [item["ref"] for item in facts_of(writer.calls[1][1])["follow_ups"]] == [ref]
    _went_on(events, follow_ups.ADDED, goal, ref, LATER, 1)
    _shown(client, goal, write=True)
    assert len(writer.calls) == 3
    assert facts_of(writer.calls[2][1])["follow_ups"][0]["pull_requests"] == [PR, LATER]


def test_a_tracker_read_that_fails_for_a_follow_up_writes_no_suggestions_again(world, monkeypatch):
    """The digest holds what Muxxy's records say of a follow-up, never what its tracker read says: a read that
    fails, then works, changes nothing it is written from."""
    client, events, tracker, _, writer = world
    monkeypatch.setattr(whats_left, "ISSUE_SECONDS", 0.0)
    goal = _feature(client)
    set_status(goal["id"], "met")
    ref = _issue(tracker)
    _went_on(events, follow_ups.FILED, goal, ref)
    written = _shown(client, goal, write=True)["steps"]

    tracker.down = {ref}
    down = _shown(client, goal, write=True)
    tracker.down = False
    up = _shown(client, goal, write=True)

    assert down["follow_ups"][0]["unread"] == whats_left.UNREAD and up["follow_ups"][0]["unread"] == ""
    assert down["steps"] == up["steps"] == written and (down["stale"], up["stale"]) == (False, False)
    assert len(writer.calls) == 1


def test_while_the_follow_ups_cannot_be_read_no_suggestions_are_written(world, monkeypatch):
    """Facts without the follow-ups would suggest work they cover, and the next read would pay to write the
    suggestions again."""
    from meta_harness import remote

    client, events, _, _, writer = world
    goal = _feature(client)
    set_status(goal["id"], "met")
    real = events.read

    def down(*args, **kwargs):
        raise remote.Unreachable("events", "connection refused")

    monkeypatch.setattr(events, "read", down)
    none = _shown(client, goal, write=True)
    assert (none["steps"], none["why"], writer.calls) == ([], whats_left.FOLLOW_UPS_UNREAD, [])

    monkeypatch.setattr(events, "read", real)
    written = _shown(client, goal, write=True)["steps"]
    monkeypatch.setattr(events, "read", down)
    kept = _shown(client, goal, write=True)

    assert (kept["steps"], kept["why"], len(writer.calls)) == (written, "", 1)


def _plan_left_out(client: TestClient, tracker: Tracker, waits_on: str | None = None) -> tuple[dict, str, str | None]:
    """An ended goal whose approved plan left one issue out, as (goal, that issue, the issue it waits on)."""
    label = _label()
    goal = _goal(client, label)
    out = tracker.add(REPO, _number(), labels=[label], title="Old export")
    first = tracker.add(REPO, _number(), title="Fix the writer") if waits_on else None
    item = {"ref": out, "decision": "leave_out", "reason": "Not needed yet.", "depends_on": [first] if first else []}
    with db.connect(autocommit=True) as conn:
        plans.save(
            conn, goal["id"], [], [], "planned", "dave", items=[item], issues=[{"ref": out, "title": "Old export"}]
        )
        plans.set_approved(conn, goal["id"])
        store.plan_leave_out(conn, goal["id"], out, REPO)
    set_status(goal["id"], "canceled")
    return goal, out, first


def test_an_ended_goal_lists_an_issue_its_plan_left_out_with_the_plans_reason(world):
    client, _, tracker, _, _ = world
    goal, out, _ = _plan_left_out(client, tracker)

    [left] = _shown(client, goal)["left"]

    assert (left["ref"], left["title"], left["group"]) == (out, "Old export", "left_out")
    assert left["why"]["text"] == "Not needed yet."
    assert (left["waits_on"], left["can_start"], left["can_close"]) == ([], True, False)


def test_a_left_out_issue_that_waits_on_an_open_issue_cannot_start_until_that_issue_is_closed(world):
    client, _, tracker, _, _ = world
    goal, out, first = _plan_left_out(client, tracker, waits_on="yes")

    [left] = _shown(client, goal)["left"]

    assert left["waits_on"] == [first] and left["can_start"] is False
    assert first in left["why_not"] and "once that issue is done" in left["why_not"]

    tracker.issues[first].state = "closed"
    whats_left._issues.clear()
    [left] = _shown(client, goal)["left"]
    assert left["can_start"] is True
