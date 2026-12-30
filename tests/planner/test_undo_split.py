"""Undo split: an open split issue takes back its parts that are not done and runs as one (undo_split.py)."""

import pytest

from meta_harness import db
from meta_harness.planner import splits, store
from meta_harness.trackers.base import TrackerError

from .test_planner import OPERATOR, _number, migrated, registry  # noqa: F401
from .test_sizing import CHECKS, REPO, _goal, _payloads, _shown, _sweep, _task, world  # noqa: F401


def _split(client, tracker, sizer, parts: int, by_hand, unplanned: set[str]) -> tuple[dict, str, list[str]]:
    """An active goal with a large issue a person split into `parts` parts, each with a queued task after a sweep:
    the goal's plan took it in once it was split."""
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=f"Everything.\n\nPaths: console\n\n{CHECKS}", labels=[goal["label"]])
    sizer.answers[ref] = {"size": "large", "reasons": ["22 files"], "missing": [], "split": []}
    by_hand(ref)
    _sweep(client, goal)
    drafts = [{"title": f"Part {n}", "body": f"Part {n}.\n\nPaths: console\n\n{CHECKS}"} for n in range(parts)]
    split = client.post(f"/v1/goals/{goal['id']}/issues/split", json={"ref": ref, "issues": drafts}, headers=OPERATOR)
    assert split.status_code == 201, split.text
    unplanned.discard(ref)
    _sweep(client, goal)
    return goal, ref, split.json()["created"]


def _closing(tracker) -> list[str]:
    """Gives the fake tracker the close it lacks: each ref closed as won't do, in order."""
    closed: list[str] = []

    async def close_unplanned(ref: str) -> bool:
        closed.append(ref)
        tracker.issues[ref].state = "closed"
        return True

    tracker.close_unplanned = close_unplanned
    return closed


def test_undoing_a_split_closes_the_waiting_parts_and_gives_the_original_one_task_naming_the_done_ones(
    world,  # noqa: F811
    split_by_hand,
    unplanned,
):
    client, events, tracker, tasks, sizer = world
    goal, ref, parts = _split(client, tracker, sizer, 5, split_by_hand, unplanned)
    closed = _closing(tracker)
    done, waiting = parts[:2], parts[2:]
    for part in done:
        tasks.set_status(_task(tasks, part)["id"], "closed")
        tracker.issues[part].state = "closed"
    assert all(_task(tasks, part)["status"] == "queued" for part in waiting)

    card = _shown(client, goal)[ref]
    assert card["undo_split"] == {
        "offered": True,
        "says": f"Undo the split: {splits.short(ref)} takes back its 3 parts that have not started.",
    }

    undone = client.post(f"/v1/goals/{goal['id']}/issues/undo-split", json={"ref": ref}, headers=OPERATOR)

    assert undone.status_code == 200, undone.text
    assert (undone.json()["taken_back"], undone.json()["done"], undone.json()["errors"]) == (waiting, done, [])
    assert closed == waiting, "the parts not started close in the tracker"
    assert all(_task(tasks, part)["status"] == "canceled" for part in waiting), "their waiting tasks end"
    said = dict(tracker.comments)
    assert all(said[part].startswith(f"Taken back into {splits.short(ref)}") for part in waiting)
    assert said[ref].startswith("Undid the split: this issue takes back")
    assert all(splits.short(part) in said[ref] for part in parts)
    assert _payloads(events, "issue_split_undone") == [
        {"ref": ref, "goal_id": goal["id"], "taken_back": waiting, "done": done}
    ]

    _sweep(client, goal)
    shown = _shown(client, goal)
    assert not any(part in shown for part in waiting), "the parts taken back left the goal"
    assert all(part in shown for part in done), "the done parts stay done"
    original = shown[ref]
    assert (original["split_into"], original["was_split"], original["held_reason"]) == ([], False, None)
    task = _task(tasks, ref)
    assert task is not None, "the original is one task again"
    brief = task["description"]
    assert "## Already done" in brief
    assert all(splits.short(part) in brief for part in done)
    assert not any(splits.short(part) in brief for part in waiting)

    _sweep(client, goal)
    assert _shown(client, goal)[ref]["split_into"] == [], "sizing does not split it again"
    assert [t for t in tasks.tasks.values() if t["external_ref"] == ref] == [task], "still one task"


def test_the_route_refuses_while_a_part_runs_and_names_it(world, split_by_hand, unplanned):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    goal, ref, parts = _split(client, tracker, sizer, 3, split_by_hand, unplanned)
    closed = _closing(tracker)
    tasks.set_status(_task(tasks, parts[1])["id"], "running")
    wait = f"Wait for {splits.short(parts[1])} to finish, or cancel it."

    assert _shown(client, goal)[ref]["undo_split"] == {"offered": False, "says": wait}
    refused = client.post(f"/v1/goals/{goal['id']}/issues/undo-split", json={"ref": ref}, headers=OPERATOR)

    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"] == f"{parts[1]} is at work. Wait for {parts[1]} to finish, or cancel it."
    assert closed == [] and _shown(client, goal)[ref]["split_into"] == parts, "nothing changed"
    assert all(_task(tasks, part)["status"] != "canceled" for part in parts)


def test_a_part_whose_close_is_refused_keeps_its_comment_and_is_never_told_it_twice(world, split_by_hand, unplanned):  # noqa: F811
    """The tracker took a part's "Taken back" comment and refused the close: the part's link keeps the comment
    (closing.py). Close removed then closes it with its own reason, and the first comment is not posted again."""
    client, events, tracker, tasks, sizer = world
    goal, ref, parts = _split(client, tracker, sizer, 2, split_by_hand, unplanned)
    refuse = [True]

    async def close_unplanned(part: str) -> bool:
        if refuse[0]:
            raise TrackerError("the tracker is busy", retryable=False)
        tracker.issues[part].state = "closed"
        return True

    tracker.close_unplanned = close_unplanned

    undone = client.post(f"/v1/goals/{goal['id']}/issues/undo-split", json={"ref": ref}, headers=OPERATOR)

    assert undone.status_code == 200, undone.text
    still = [f"{splits.short(part)} is still open: the tracker is busy. Close it by hand" for part in parts]
    assert undone.json()["errors"] == still
    with db.connect(autocommit=True) as conn:
        kept = [store.link(conn, part)["closing_said"] for part in parts]
    assert kept == [splits.taken_back(ref)] * 2

    refuse[0] = False
    part = parts[0]
    closed = client.post(f"/v1/goals/{goal['id']}/issues/{part.replace('#', '%23')}/close", headers=OPERATOR)

    assert closed.status_code == 200, closed.text
    said = [body for r, body in tracker.comments if r == part]
    assert len(said) == 2 and said[0].startswith("Taken back into") and said[1].startswith("Closed as won't do")


def test_an_issue_not_split_is_not_undone(world):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=f"Small.\n\nPaths: console\n\n{CHECKS}", labels=[goal["label"]])
    _sweep(client, goal)

    refused = client.post(f"/v1/goals/{goal['id']}/issues/undo-split", json={"ref": ref}, headers=OPERATOR)

    assert refused.status_code == 409 and "not split" in refused.json()["detail"]
    assert _shown(client, goal)[ref]["undo_split"] is None


def test_a_brief_names_the_done_parts_only_when_there_are_some():
    assert splits.with_done_parts("Do it.", None) == "Do it."
    assert splits.with_done_parts("Do it.", []) == "Do it."
    brief = splits.with_done_parts("Do it.", [{"ref": "jira:VL-2", "title": "Add the route"}])
    assert brief.startswith("Do it.\n\n## Already done") and "- VL-2: Add the route" in brief


def test_the_confirm_says_not_done_when_a_part_taken_back_had_stopped():
    rows = {
        "jira:VL-2": {"ref": "jira:VL-2", "state": "open", "task_id": "t-1", "task_status": "failed"},
        "jira:VL-3": {"ref": "jira:VL-3", "state": "open"},
    }
    offer = splits.undo_offer({"ref": "jira:VL-1", "split_into": list(rows)}, rows)
    assert offer == {"offered": True, "says": "Undo the split: VL-1 takes back its 2 parts that are not done."}


@pytest.mark.parametrize(
    "route",
    [
        "issues/undo-split",
        "issues/fix-draft",
        "issues/fix-accept",
        "issues/split",
        "issues/split-drafts",
        "set-aside/retry",
    ],
)
def test_an_issue_route_given_neither_a_ref_nor_words_is_refused_and_words_that_fit_nothing_too(world, route):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    url = f"/v1/goals/{goal['id']}/{route}"
    extra = {"parts": [{"part": "paths", "text": "x"}], "issues": [{"title": "t"}]}

    assert client.post(url, json=extra, headers=OPERATOR).status_code == 422
    nothing = client.post(url, json={**extra, "words": "issue 1"}, headers=OPERATOR)
    assert nothing.status_code == 422 and "No issue of this goal fits" in nothing.json()["detail"]
