"""Closing an issue removed from a goal as won't do, from the Remove dialog (planner/close_removed.py)."""

from meta_harness.trackers.base import TrackerError

from .test_planner import OPERATOR, _number, migrated, registry  # noqa: F401
from .test_sizing import CHECKS, REPO, _goal, _sweep, world  # noqa: F401


def _url(goal: dict, ref: str, close: bool = False) -> str:
    return f"/v1/goals/{goal['id']}/issues/{ref.replace('#', '%23')}" + ("/close" if close else "")


def test_a_removed_issue_closes_as_wont_do_with_a_comment_saying_who_removed_it(world):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    closed: list[str] = []

    async def close_unplanned(ref: str) -> bool:
        closed.append(ref)
        return True

    tracker.close_unplanned = close_unplanned
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=f"Fix it.\n\nPaths: docs\n\n{CHECKS}", labels=[goal["label"]])
    _sweep(client, goal)

    held = client.post(_url(goal, ref, close=True), headers=OPERATOR)
    assert held.status_code == 409 and "Remove it from the goal, then close it" in held.json()["detail"]
    assert closed == []

    assert client.delete(_url(goal, ref), headers=OPERATOR).status_code == 200
    done = client.post(_url(goal, ref, close=True), headers=OPERATOR)

    assert done.status_code == 200, done.text
    assert done.json() == {"ref": ref, "closed": True}
    assert closed == [ref]
    said = [body for r, body in getattr(tracker, "comments", []) if r == ref]
    assert said and "Closed as won't do: dave removed this issue from the goal" in said[-1]
    # Its close is told to every page and pass that follows the goal's issues.
    told = [(e["payload"], e["actor"]) for e in events.stored.values() if e["event_type"] == "issue_closed"]
    assert told == [({"ref": ref, "goal_id": goal["id"]}, "dave")]


def test_a_tracker_that_will_not_close_it_says_why_and_the_issue_stays_removed(world):  # noqa: F811
    client, events, tracker, tasks, sizer = world

    async def close_unplanned(ref: str) -> bool:
        raise TrackerError("VL-7 is 'To Do' and its workflow has no move to 'Abandoned'", retryable=False)

    tracker.close_unplanned = close_unplanned
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=f"Fix it.\n\nPaths: docs\n\n{CHECKS}", labels=[goal["label"]])
    _sweep(client, goal)
    assert client.delete(_url(goal, ref), headers=OPERATOR).status_code == 200

    refused = client.post(_url(goal, ref, close=True), headers=OPERATOR)

    assert refused.status_code == 502
    assert refused.json()["detail"].startswith(f"{ref} was removed from the goal but is still open: VL-7 is")
    stranger = f"github:{REPO}#{_number()}"
    assert client.post(_url(goal, stranger, close=True), headers=OPERATOR).status_code == 404


def test_a_close_refused_after_the_comment_is_tried_again_without_a_second_comment(world):  # noqa: F811
    """The tracker took the comment and refused the close: the next press only closes (closing.py)."""
    client, events, tracker, tasks, sizer = world
    refuse = [True]

    async def close_unplanned(ref: str) -> bool:
        if refuse[0]:
            raise TrackerError("the tracker is busy", retryable=False)
        return True

    tracker.close_unplanned = close_unplanned
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=f"Fix it.\n\nPaths: docs\n\n{CHECKS}", labels=[goal["label"]])
    _sweep(client, goal)
    assert client.delete(_url(goal, ref), headers=OPERATOR).status_code == 200

    assert client.post(_url(goal, ref, close=True), headers=OPERATOR).status_code == 502
    refuse[0] = False
    done = client.post(_url(goal, ref, close=True), headers=OPERATOR)

    assert done.status_code == 200, done.text
    assert done.json() == {"ref": ref, "closed": True}
    said = [body for r, body in getattr(tracker, "comments", []) if r == ref]
    assert len(said) == 1, "the comment is posted once"


def test_a_skipped_comment_leaves_the_removed_issue_open(world):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    closed: list[str] = []

    async def close_unplanned(ref: str) -> bool:
        closed.append(ref)
        return True

    async def post(ref: str, body: str, progress: bool = True) -> bool:
        return False

    tracker.close_unplanned = close_unplanned
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=f"Fix it.\n\nPaths: docs\n\n{CHECKS}", labels=[goal["label"]])
    _sweep(client, goal)
    assert client.delete(_url(goal, ref), headers=OPERATOR).status_code == 200
    tracker.post = post

    skipped = client.post(_url(goal, ref, close=True), headers=OPERATOR)

    assert skipped.status_code == 502, skipped.text
    assert "skipped the comment" in skipped.json()["detail"]
    assert closed == [], "no close without the comment that says why"
