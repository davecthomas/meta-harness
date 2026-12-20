"""An issue a person wrote is made ready by the issue builder as its goal takes it in (planner/taking_in.py): what
it lacks is drafted and written into it, it is sized once for its words, and one too large for one run is split into
parts the builder files, at every autonomy level, with no button to press. A step that fails holds the issue.

The goal and its sweep run against Postgres with a fake tracker, a fake Task API and a fake event service. No model
is called: the builder's calls are answered by tests/conftest.py (no_model_for_issues), and sizing by the fake sizer.
"""

import re
from datetime import UTC, datetime, timedelta

import pytest

from meta_harness import db, display
from meta_harness.planner import completing, issue_builder, splits, store
from meta_harness.supervisor import ledger

from .test_fix_issue import world  # noqa: F401
from .test_issue_builder import PICKUP, muxxy  # noqa: F401
from .test_planner import OPERATOR, _number, migrated, registry  # noqa: F401
from .test_sizing import CHECKS, REPO, _goal, _payloads, _shown, _sized, _sweep, _task

COMPLETE = f"Fix the card.\n\nPaths: console\n\n{CHECKS}"
LEVELS = ("ask", "standard", "full", "yolo")


@pytest.fixture
def every_level(monkeypatch):
    """A task policy that offers every level of autonomy."""
    from meta_harness.config import store as config_store

    current = config_store.current_document
    monkeypatch.setattr(
        config_store,
        "current_document",
        lambda kind: {**current(kind), "autonomy_modes": list(LEVELS)} if kind == "task_policy" else current(kind),
    )


def _link(ref: str) -> dict:
    with db.connect(autocommit=True) as conn:
        found = store.link(conn, ref)
    assert found is not None
    return found


def _goal_row(goal: dict) -> dict:
    with db.connect(autocommit=True) as conn:
        found = store.get(conn, goal["id"])
    assert found is not None
    return found


def _asked(client) -> list[str]:
    """The refs of the issues the needs list asks a person about."""
    return [need.get("ref") for need in client.get("/v1/needs", headers=OPERATOR).json()["needs"]]


@pytest.mark.parametrize("autonomy", LEVELS)
def test_an_issue_no_plan_covers_is_completed_in_place_at_every_level_with_no_button(
    world,  # noqa: F811
    unplanned,
    every_level,
    autonomy,
):
    client, events, tracker, tasks, sizer = world
    goal = _goal(client, autonomy=autonomy)
    ref = tracker.add(REPO, _number(), body="Fix the card.", labels=[goal["label"]])
    unplanned.add(ref)

    swept = _sweep(client, goal)

    # Its checks and its Paths: line are written into it, each a section the writing pass read, and it is Muxxy's.
    assert [(r, heading) for r, heading, _ in tracker.sections] == [(ref, "Acceptance checks"), (ref, "Paths")]
    assert tracker.marked == [ref]
    assert tracker.issues[ref].checks == ["make test"] and tracker.issues[ref].paths == ["src"]
    [drafted] = _payloads(events, "issue_fix_drafted")
    assert (drafted["ref"], drafted["goal_id"]) == (ref, goal["id"])
    # It is sized as it reads now, once, and then waits for a plan as any issue that joined after one.
    assert sizer.calls == [ref] and _sized(events, ref) == [(goal["id"], "0.0002")]
    assert ref in swept["held"] and _task(tasks, ref) is None
    card = _shown(client, goal)[ref]
    assert card["held_kind"] == "after_plan" and card["missing"] == [] and card["fixable"] is False

    if autonomy in ("full", "yolo"):
        # A goal that asks nobody plans again itself to take it in.
        assert _goal_row(goal)["status"] == "planning"
        return
    _sweep(client, goal)
    assert len(tracker.sections) == 2 and sizer.calls == [ref], "nothing is written or paid for twice"


def test_an_issue_a_plan_decided_on_is_sized_and_never_completed_again(world):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    gap = tracker.add(REPO, _number(), body=f"Fix it.\n\n{CHECKS}", labels=[goal["label"]])
    large = tracker.add(REPO, _number(), body=COMPLETE, labels=[goal["label"]])
    sizer.answers[large] = {"size": "large", "reasons": ["22 files"], "missing": [], "split": ["One", "Two"]}

    _sweep(client, goal)

    # The plan's run completed what it decided on: the builder writes nothing into it, and a large one runs as one.
    assert tracker.sections == [] and _payloads(events, "issue_fix_drafted") == []
    assert _task(tasks, gap) is not None and _shown(client, goal)[gap]["missing"] == ["paths"]
    assert (_task(tasks, large) or {}).get("complexity") == "high" and tracker.created == []
    assert sorted(sizer.calls) == sorted([gap, large])


def test_a_failed_draft_holds_the_issue_with_when_muxxy_tries_again_and_an_edit_is_tried_at_once(
    world,  # noqa: F811
    unplanned,
    monkeypatch,
):
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body="Fix the card.\n\nPaths: console", labels=[goal["label"]])
    unplanned.add(ref)
    tries: list[str] = []
    draft_fix = completing.draft_fix

    async def failing(issue, parts, known_paths, checks, transport=None, tree=None):
        tries.append(issue.body)
        raise completing.FixError("The model did not finish (length).")

    monkeypatch.setattr(completing, "draft_fix", failing)
    before = datetime.now(UTC)

    assert ref in _sweep(client, goal)["held"]

    link = _link(ref)
    assert link["held_kind"] == "gaps" and link["task_id"] is None and tracker.sections == []
    assert link["held_reason"].startswith("Muxxy could not fill in what it lacks: The model did not finish (length).")
    # The issue's tracker is told, so the time is in the display setting's time zone, which it names.
    at = re.search(r"It tries again at (.+), or you can add it yourself$", link["held_reason"])
    due = before + issue_builder.COMPLETE_WAIT
    assert at and at[1] in {display.time(due, zone_name=True), display.time(due + timedelta(minutes=1), zone_name=True)}
    assert sizer.calls == [], "nothing is sized before it is complete"
    # Muxxy tries again itself, so no one is asked, and its card offers no Fix with AI. Its author may edit it.
    assert ref not in _asked(client)
    card = _shown(client, goal)[ref]
    assert card["held_buttons"] == [] and card["fixable"] is False

    # Within its wait nothing is paid for again, and the reason, which its tracker is told, stays as it was.
    _sweep(client, goal)
    assert len(tries) == 1 and _link(ref)["held_reason"] == link["held_reason"]

    # Its author edits it: the new words are tried at once, and drafted now.
    monkeypatch.setattr(completing, "draft_fix", draft_fix)
    tracker.issues[ref].body += "\n\nOnly the sizing card."
    _sweep(client, goal)
    assert [(r, heading) for r, heading, _ in tracker.sections] == [(ref, "Acceptance checks")]
    assert _link(ref)["held_kind"] == "after_plan" and sizer.calls == [ref]


def test_an_issue_that_cannot_be_sized_waits_and_is_sized_once_it_can(world, unplanned):  # noqa: F811
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=COMPLETE, labels=[goal["label"]])
    unplanned.add(ref)
    sizer.fail = True

    _sweep(client, goal)

    link = _link(ref)
    assert link["held_kind"] == "gaps" and link["held_reason"].startswith("Muxxy could not check its size")
    assert re.search(r"It tries again at \d{1,2}:\d{2} [AP]M [A-Z]{3}$", link["held_reason"])
    sizer.fail = False
    _sweep(client, goal)
    assert sizer.calls == [ref], "not paid for again within its wait"
    tracker.issues[ref].body += "\n\nEdited."
    _sweep(client, goal)
    assert sizer.calls == [ref, ref] and _link(ref)["held_kind"] == "after_plan"


def test_an_issue_too_large_for_one_run_is_split_and_each_part_is_recorded_before_its_move(
    muxxy,  # noqa: F811
    unplanned,
):
    client, events, tracker, tasks = muxxy
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=COMPLETE, labels=[goal["label"]])
    unplanned.add(ref)
    tracker.sizer.large.add(ref)
    recorded: dict[str, list[str]] = {}
    move = tracker.make_ready

    async def watched(moved: str):
        recorded[moved] = list(_link(ref)["split_into"] or [])
        return await move(moved)

    tracker.make_ready = watched

    _sweep(client, goal)

    created = _link(ref)["split_into"]
    assert [issue.title for issue in tracker.created] == ["One", "Two"] and len(created) == 2
    assert recorded == {created[0]: created[:1], created[1]: created}, "each part is on the goal before its move"
    assert {part: tracker.status[part] for part in created} == dict.fromkeys(created, PICKUP)
    number = "#" + ref.rsplit("#", 1)[-1]
    assert all(f"\nSplit from {number}\n" in issue.body for issue in tracker.created)
    assert all(issue.labels == [goal["label"]] for issue in tracker.created)
    assert getattr(tracker, "sections", []) == [], "nothing is written into the original"
    [done] = ledger.read(ref=ref)
    assert (done["remedy"], done["situation"], done["outcome"], done["try"]) == ("auto_split", "held_large", "done", 1)
    assert _payloads(events, "split_drafted")[-1]["usd_cost"] == "0.0030"
    assert _payloads(events, "issue_split")[-1] == {"ref": ref, "goal_id": goal["id"], "issues": created}
    card = _shown(client, goal)[ref]
    assert card["split_into"] == created and card["held_buttons"] == []

    _sweep(client, goal)
    assert len(tracker.created) == 2 and len(ledger.read(ref=ref)) == 1, "split once"


def test_a_failed_split_holds_the_issue_with_split_and_run_as_one_task_and_is_not_tried_past_its_tries(
    world,  # noqa: F811
    unplanned,
    monkeypatch,
):
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=COMPLETE, labels=[goal["label"]])
    unplanned.add(ref)
    sizer.answers[ref] = {"size": "large", "reasons": ["22 files"], "missing": [], "split": ["One", "Two"]}
    asked: list[str] = []

    async def failing(issue, titles, transport=None, origin=""):
        asked.append(issue.ref)
        raise splits.SplitError("the HTTP Gateway answered 503: busy")

    monkeypatch.setattr(splits, "draft", failing)

    _sweep(client, goal)

    link = _link(ref)
    assert link["held_kind"] == "size" and link["split_into"] is None and tracker.created == []
    assert link["held_reason"] == (
        "it is too large for one run, and Muxxy could not split it: the HTTP Gateway answered 503: busy. "
        "Press Split, or Run as one task"
    )
    card = _shown(client, goal)[ref]
    assert card["held_buttons"] == ["split", "run_anyway"] and card["fixable"] is False
    assert ref in _asked(client)
    [failed] = ledger.read(ref=ref)
    assert (failed["outcome"], failed["try"], failed["of"]) == ("failed", 1, 1)
    assert failed["next"] == "split it, or run it as one, from the goal's page"

    # Its one try is used: it waits for a person, and nothing is drafted or recorded again.
    _sweep(client, goal)
    assert asked == [ref] and len(ledger.read(ref=ref)) == 1 and _link(ref)["held_reason"] == link["held_reason"]

    # A person's Run as one task keeps it whole: once a plan takes it in, it runs.
    ran = client.post(f"/v1/goals/{goal['id']}/issues/run-anyway", json={"ref": ref}, headers=OPERATOR)
    assert ran.status_code == 200, ran.text
    unplanned.discard(ref)
    _sweep(client, goal)
    assert (_task(tasks, ref) or {}).get("complexity") == "high"
