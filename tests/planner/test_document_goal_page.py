"""What a goal from a document says and offers on its page at each stage: the line at the top of the page
(goal_standing.py, stages.py), the buttons of a goal that stopped after a stage (goal_types.later_stops), the move to
the stop its owner picks (document_flow.next_stage) and what its document went through (document_story.py)."""

import dataclasses

import pytest

from meta_harness import said
from meta_harness.planner import document_fix, document_story, goal_types, stages, store

from . import document_reviews
from .document_reviews import ASKS, BLOCKS
from .document_reviews import goal as _goal
from .document_reviews import needs as _needs
from .document_reviews import read as _read
from .test_document_improve import FIXED, PR, _fix_task, _in_a_file, _merged, host  # noqa: F401
from .test_planner import OPERATOR, migrated, registry  # noqa: F401
from .test_planning import _planned, draft, world  # noqa: F401

# Words a goal that stopped where its owner set it to stop never says of itself.
PAUSED = ("paused", "Resume")


def _row(goal: dict) -> dict:
    """The goal's row as the planner reads it."""
    from meta_harness import db

    with db.session(autocommit=True) as conn:
        return store.get(conn, goal["id"])


def _improved(client, events, tasks, host, goal: dict) -> dict:  # noqa: F811
    """The goal's review blocks, its fix merges, and the next review passes: it stops after Improve."""
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _merged(client, tasks, host, goal, FIXED)
    return document_reviews.ends(
        client, events, tasks, goal, {**document_reviews.CLEAN, "previous": [{"id": "d1-1", "fixed": True}]}
    )


@pytest.mark.db
def test_a_goal_stopped_after_improve_says_how_it_ended_and_offers_plan_and_plan_and_build(world, host):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="improve")

    ended = _improved(client, events, tasks, host, goal)

    assert (ended["status"], ended["ending"]) == ("paused", "improved")
    standing = ended["standing"]
    assert (standing["state"], standing["stage"]) == ("stopped", "improve")
    assert (standing["reason"], standing["ask"]) == said.stopped_after("improved")
    assert not any(word in standing["said"] for word in PAUSED), "it stopped where its owner set it to stop"
    assert ended["moves"] == ["plan_document", "plan_build_document", "cancel", "change", "follow_up"]
    [need] = _needs(client, goal)
    assert (need["action"], need["stops"]) == ("plan_document", ["plan", "build"]), "one need, a button for each stop"
    assert "Plan this document" not in need["what"], "the sentence names no button"
    panel = client.get(f"/v1/goals/{goal['id']}/updates", headers=OPERATOR).json()
    assert panel["says"]["paused"]["text"] == said.updates_served()["stopped"]["text"]
    assert not any(word in panel["says"]["paused"]["text"] for word in PAUSED)


@pytest.mark.db
def test_a_goal_stopped_after_a_clean_review_offers_plan_and_plan_and_build(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="review")

    ended = document_reviews.ends(client, events, tasks, goal, document_reviews.CLEAN)

    assert ended["moves"] == [
        "improve_document",
        "plan_document",
        "plan_build_document",
        "cancel",
        "change",
        "follow_up",
    ]
    assert ended["standing"]["state"] == "stopped" and ended["standing"]["stage"] == "review"
    [need] = _needs(client, goal)
    assert need["stops"] == ["plan", "build"], "a clean review leaves nothing to fix, so Improve is not offered"


@pytest.mark.db
def test_plan_and_build_plans_a_stopped_goal_and_builds_once_its_plan_is_approved(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="review")
    document_reviews.ends(client, events, tasks, goal, document_reviews.CLEAN)

    moved = client.post(f"/v1/goals/{goal['id']}/resume", json={"stop": "build"}, headers=OPERATOR)

    assert moved.status_code == 200, moved.text
    planning = _read(client, goal)
    assert (planning["status"], planning["stage"], planning["stop"]) == ("planning", "plan", "build")
    assert ("goal_stage_moved", {"goal_id": goal["id"], "from": "review", "to": "plan"}) in events.events
    _planned(client, events, tasks, goal, [draft("csv")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    built = _read(client, goal)
    assert built["status"] == "active" and built["ending"] is None, "approving its plan builds it: no stop"


@pytest.mark.db
def test_plan_moves_a_goal_stopped_after_its_review_straight_to_its_plan(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="review")
    document_reviews.ends(client, events, tasks, goal, document_reviews.CLEAN)

    moved = client.post(f"/v1/goals/{goal['id']}/resume", json={"stop": "plan"}, headers=OPERATOR)

    assert moved.status_code == 200, moved.text
    planning = _read(client, goal)
    assert (planning["status"], planning["stage"], planning["stop"]) == ("planning", "plan", "plan")


@pytest.mark.db
def test_a_stop_the_goal_does_not_offer_says_it_moved_on(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="review")
    document_reviews.ends(client, events, tasks, goal, document_reviews.CLEAN)

    refused = client.post(f"/v1/goals/{goal['id']}/resume", json={"stop": "review"}, headers=OPERATOR)

    assert refused.status_code == 409 and refused.json()["detail"] == said.MOVED_ON
    assert _read(client, goal)["status"] == "paused", "nothing moved"


@pytest.mark.db
def test_the_line_at_the_top_says_what_muxxy_does_at_each_stage(world, host):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="improve")
    _in_a_file(goal, host)
    document_reviews.turn(client)

    reviewing = _read(client, goal)["standing"]
    assert (reviewing["reason"], reviewing["stage"]) == ("Muxxy is reviewing the document", "review")

    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    fixing = _read(client, goal)["standing"]
    assert (fixing["reason"], fixing["stage"]) == ("Muxxy is fixing the document in a pull request", "improve")

    fix = _fix_task(tasks, goal)
    fix.update(pr_url=PR, status="running")
    document_reviews.turn(client)
    served = _read(client, goal)["standing"]
    assert (served["reason"], served["ask"]) == said.stage("improve", "pull", 7), "its task is open: it is fixing"
    assert stages.standing(_row(goal), [fix]).works == said.stage("improve", "pull", 7)
    assert stages.standing(_row(goal), []).works == said.stage("improve", "merged"), (
        "its task closed with its pull request: the line says the fix merged before the next pass records it"
    )

    _merged(client, tasks, host, goal, FIXED)
    again = _read(client, goal)["standing"]
    assert (again["reason"], again["stage"]) == said.stage("review", "again")[:1] + ("review",)


def _fix(**fields) -> document_fix.Fix:
    """A fix row as document_fix serves it."""
    base = document_fix.Fix(
        goal_id="g",
        round=1,
        version="v1",
        ref="ISSUE-1",
        task_id="t-fix",
        repo="acme/app",
        path="docs/spec.md",
        finding_ids=(),
        seed=None,
        state=document_fix.LANDED,
        why="",
        pr_url="https://github.com/acme/app/pull/1852",
        told_at=None,
        linked_at=None,
        asked_by="dave",
        created_at="2026-12-19T00:00:00+00:00",
        updated_at="2026-12-19T00:00:00+00:00",
        landed_at="2026-12-19T01:00:00+00:00",
        read_at=None,
    )
    return dataclasses.replace(base, **fields)


def _finding(id: str, status: str = "open", severity: str = "blocking") -> dict:
    return {"id": id, "status": status, "severity": severity}


def test_the_story_says_what_each_review_found_and_that_muxxy_fixed_it_in_its_pull_request():
    first = [_finding(f"d1-{n}", "fixed") for n in range(1, 6)]
    found = [
        {"round": 1, "state": "done", "task_id": "t-1", "summary": "", "findings": first},
        {"round": 2, "state": "done", "task_id": "t-2", "summary": "", "findings": []},
    ]
    fix = _fix(finding_ids=tuple(f["id"] for f in first))

    told = document_story.told(found, [fix])

    assert told == {
        "says": "The first review found 5 problems. Muxxy fixed all 5 in pull request #1852. "
        "The second review found no new problems.",
        "pulls": [{"number": 1852, "url": fix.pr_url}],
    }


def test_the_story_says_a_fix_under_way_and_what_is_still_open():
    found = [
        {
            "round": 1,
            "state": "done",
            "task_id": "t-1",
            "summary": "",
            "findings": [_finding("d1-1"), _finding("d1-2", severity="advice")],
        }
    ]
    fix = _fix(state=document_fix.RUNNING, finding_ids=("d1-1",), pr_url="")

    told = document_story.told(found, [fix])

    assert told == {
        "says": "The first review found 2 problems. Muxxy is fixing them in a pull request. 1 problem still blocks. "
        "1 suggestion is still open.",
        "pulls": [],
    }
    assert document_story.told([], []) is None, "no review yet: nothing to tell"


def test_a_fix_told_waits_for_its_merge_and_open_problems_told_as_accepted():
    assert said.fix_told("running", 1858, 2, 2) == "Muxxy is fixing them in pull request #1858."
    assert said.fix_told("running", 1858, 2, 2, merge=True) == (
        "Muxxy fixed them in pull request #1858, which waits for you to merge it."
    )
    assert said.still_open(2, 0) == "2 problems still block."
    assert said.still_open(2, 0, accepted=True) == "You accepted the document with 2 problems still open."
    assert said.still_open(1, 0, accepted=True) == "You accepted the document with 1 problem still open."


def test_the_story_says_a_fix_that_waits_for_its_merge_and_problems_its_owner_accepted():
    found = [{"round": 1, "state": "done", "task_id": "t-1", "summary": "", "findings": [_finding("d1-1")]}]
    fix = _fix(state=document_fix.RUNNING, finding_ids=("d1-1",))

    waits = document_story.told(found, [fix], merging=frozenset({"t-fix"}))
    accepted = document_story.told(found, [], accepted=True)

    assert (
        waits is not None
        and "Muxxy fixed them in pull request #1852, which waits for you to merge it." in waits["says"]
    )
    assert accepted == {
        "says": "The first review found 1 problem. You accepted the document with 1 problem still open.",
        "pulls": [],
    }


@pytest.mark.parametrize(
    ("row", "accepted"),
    [
        ({"status": "paused", "stage": "review", "stops_after": "review", "stage_ending": "accepted"}, True),
        ({"status": "planning", "stage": "plan", "stops_after": "build"}, True),
        ({"status": "reviewing", "stage": "review", "stops_after": "build"}, False),
        ({"status": "canceled", "stage": "review", "stops_after": "build"}, False),
    ],
)
def test_a_goal_past_its_documents_stages_accepted_what_was_left_open(row: dict, accepted: bool):
    assert document_story.accepted({"id": "g", "goal_type": "spec", **row}) is accepted


def test_later_stops_are_the_stops_after_the_one_a_goal_stopped_after():
    improved = {"id": "g", "status": "paused", "stage": "improve", "stops_after": "improve", "stage_ending": "improved"}
    improved |= {"goal_type": "spec"}

    assert goal_types.later_stops(improved) == ["plan", "build"]
    assert [goal_types.stop_button(improved, stop) for stop in ["plan", "build"]] == [
        "plan_document",
        "plan_build_document",
    ]
    assert goal_types.later_stops({**improved, "status": "reviewing"}) == [], "only a stopped goal has later stops"


def _story(client, goal: dict) -> str:
    """What the goal's document went through, as its Document review section says it."""
    return client.get(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).json()["story"]["says"]


@pytest.mark.db
def test_a_fix_that_waits_for_its_merge_names_the_merge_at_the_top_and_in_the_story(world, host):  # noqa: F811
    # 2026-12-20: the top line said the pull request "passed checks and review", never "merge", with no button, and
    # the story said Muxxy was fixing the document while the pull request waited for its owner's merge.
    client, events, _, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    fix = _fix_task(tasks, goal)
    fix.update(pr_url=PR, status="running")
    document_reviews.turn(client)
    assert "Muxxy is fixing them in pull request #7." in _story(client, goal)

    fix.update(status="ready")

    standing = _read(client, goal)["standing"]
    assert (standing["state"], standing["stage"]) == ("needs_you", "improve")
    assert (standing["reason"], standing["ask"]) == said.stage("improve", "merge", 7)
    [need] = _needs(client, goal)
    assert standing["need"] == {"action": "merge", "key": need["key"]}, "the line names the need the list serves"
    assert "Muxxy fixed them in pull request #7, which waits for you to merge it." in _story(client, goal)


@pytest.mark.db
@pytest.mark.parametrize(("stop", "review"), [("review", BLOCKS), (None, ASKS)])
def test_the_story_says_its_owner_accepted_the_problems_left_open(world, stop, review):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop=stop)
    document_reviews.ends(client, events, tasks, goal, review)
    assert "1 problem still blocks." in _story(client, goal)

    accepted = client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR)

    assert accepted.status_code == 200, accepted.text
    told = _story(client, goal)
    assert "You accepted the document with 1 problem still open." in told and "still blocks" not in told


@pytest.mark.db
def test_a_goal_being_planned_says_so_at_the_top_then_names_the_plan_that_waits(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client)
    document_reviews.passed(client, events, tasks, goal)

    writing = _read(client, goal)["standing"]
    assert (writing["state"], writing["stage"], writing["need"]) == ("held", "plan", None)
    assert (writing["reason"], writing["ask"]) == said.stage("plan", "works")
    assert writing["reason"] == "Muxxy is writing the plan"

    _planned(client, events, tasks, goal, [draft("csv")])

    waiting = _read(client, goal)["standing"]
    [need] = _needs(client, goal)
    assert (waiting["state"], waiting["stage"], waiting["reason"]) == ("needs_you", "plan", need["what"])
    assert waiting["need"] == {"action": "approve_plan", "key": need["key"]}
