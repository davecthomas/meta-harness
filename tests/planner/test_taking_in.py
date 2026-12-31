"""An issue a person wrote is made ready by the issue builder as its goal takes it in (planner/taking_in.py): what
it lacks is drafted and written into it, it is sized once for its words, and one too large for one run is split into
parts the builder files, at every autonomy level, with no button to press. One that could not be completed or sized
waits for its plan as it reads (tests/planner/test_intake.py plans one).

The goal and its sweep run against Postgres with a fake tracker, a fake Task API and a fake event service. No model
is called: the builder's calls are answered by tests/conftest.py (no_model_for_issues), and sizing by the fake sizer.
"""

import logging
from datetime import UTC, datetime, timedelta

import pytest

from meta_harness import db
from meta_harness.planner import completing, filings, splits, store, taking_in
from meta_harness.supervisor import ledger

from .test_fix_issue import world  # noqa: F401
from .test_issue_builder import PICKUP, muxxy  # noqa: F401
from .test_planner import OPERATOR, _number, migrated, registry  # noqa: F401
from .test_sizing import CHECKS, REPO, _goal, _payloads, _shown, _sized, _sweep, _task

COMPLETE = f"Fix the card.\n\nPaths: console\n\n{CHECKS}"
LEVELS = ("ask", "standard", "full", "yolo")
# What completing.draft_fix raises for an answer that holds none of the parts asked for.
NONE_DRAFTED = "The model drafted none of the parts."
# The hold of an issue that joined a goal whose owner is asked to plan again (sweep.py).
PLAN_AGAIN = "it joined the goal after its plan was approved, so the plan does not cover it. Press Plan again"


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


@pytest.fixture
def drafts(monkeypatch) -> dict:
    """The builder's calls that draft what an issue lacks: the refs asked about, and whether the model answers with
    none of the parts, which completing.draft_fix raises as a FixError."""
    state = {"asked": [], "fail": False}
    draft_fix = completing.draft_fix

    async def asked(issue, parts, *args, **kwargs):
        state["asked"].append(issue.ref)
        if state["fail"]:
            raise completing.FixError(NONE_DRAFTED)
        return await draft_fix(issue, parts, *args, **kwargs)

    monkeypatch.setattr(completing, "draft_fix", asked)
    return state


def _wait_over(goal: dict, ref: str) -> None:
    """The wait after the builder's failed try is over, as it is ten minutes later."""
    key = taking_in.key(goal["id"], ref)
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    filings.keep(key, not_completed={**filings.kept(key)["not_completed"], "next_at": past})


@pytest.mark.parametrize("step", ["completing", "sizing"])
def test_an_issue_the_builder_could_not_make_ready_waits_for_its_plan_and_its_words_are_paid_for_once(
    world,  # noqa: F811
    unplanned,
    drafts,
    caplog,
    step,
):
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    body = "Fix the card.\n\nPaths: console" if step == "completing" else COMPLETE
    ref = tracker.add(REPO, _number(), body=body, labels=[goal["label"]])
    unplanned.add(ref)
    drafts["fail"], sizer.fail = step == "completing", step == "sizing"
    paid = drafts["asked"] if step == "completing" else sizer.calls

    with caplog.at_level(logging.WARNING, "meta_harness.planner"):
        swept = _sweep(client, goal)

        # It waits for a plan as any issue that joined after one, with that hold's reason and button.
        assert ref in swept["held"] and swept["unplanned"] == [ref]
        link = _link(ref)
        assert (link["held_kind"], link["held_reason"]) == ("after_plan", PLAN_AGAIN)
        assert link["task_id"] is None and tracker.sections == [] and paid == [ref]
        card = _shown(client, goal)[ref]
        assert card["held_buttons"] == ["replan"] and card["fixable"] is False

        # Its planning run fills in what it lacks: nothing more is paid for these words, however long it waits.
        _wait_over(goal, ref)
        assert _sweep(client, goal)["unplanned"] == [ref]
        assert paid == [ref] and _link(ref)["held_reason"] == PLAN_AGAIN

    why = NONE_DRAFTED if step == "completing" else "the HTTP Gateway is unreachable"
    said = [r.getMessage() for r in caplog.records if "could not make" in r.getMessage()]
    assert said == [f"could not make {ref} ready as goal {goal['id']} took it in: {why.rstrip('.')}"], "once a try"

    # Its author edits it: the new words are tried at once.
    drafts["fail"] = sizer.fail = False
    tracker.issues[ref].body += "\n\nOnly the sizing card."
    _sweep(client, goal)
    assert paid == [ref, ref] and _link(ref)["held_kind"] == "after_plan" and _link(ref)["size"] == "small"
    completed = [(ref, "Acceptance checks")] if step == "completing" else []
    assert [(r, heading) for r, heading, _ in tracker.sections] == completed


def test_an_issue_a_release_before_held_as_not_made_ready_is_listed_for_planning_by_the_next_sweep(
    world,  # noqa: F811
    unplanned,
    drafts,
):
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body=f"Fix the card.\n\n{CHECKS}", labels=[goal["label"]])
    unplanned.add(ref)
    drafts["fail"] = True
    _sweep(client, goal)
    # As that release left it: its hold, and the failed try, which named no step, with hours of its wait to go.
    held = "Muxxy could not fill in what it lacks: busy. It tries again at 10:20 UTC, or you can add it yourself"
    key = taking_in.key(goal["id"], ref)
    failed = filings.kept(key)["not_completed"]
    due = (datetime.now(UTC) + timedelta(hours=6)).isoformat()
    filings.keep(key, not_completed={**{k: v for k, v in failed.items() if k != "step"}, "next_at": due})
    with db.connect(autocommit=True) as conn:
        store.set_link_held(conn, ref, held, "gaps")
    assert _link(ref)["held_kind"] == "gaps"

    swept = _sweep(client, goal)

    assert swept["unplanned"] == [ref]
    assert (_link(ref)["held_kind"], _link(ref)["held_reason"]) == ("after_plan", PLAN_AGAIN)
    assert drafts["asked"] == [ref], "nothing more is paid for the words it failed on"


def test_an_issue_that_could_not_be_completed_is_sized_as_soon_as_its_plan_decided_on_it(
    world,  # noqa: F811
    unplanned,
    drafts,
):
    """The wait after a failed draft holds back no sizing: with no size, an issue with no checks starts no task."""
    client, events, tracker, tasks, sizer = world
    goal = _goal(client)
    ref = tracker.add(REPO, _number(), body="Fix the card.\n\nPaths: console", labels=[goal["label"]])
    unplanned.add(ref)
    drafts["fail"] = True
    _sweep(client, goal)
    assert sizer.calls == [], "nothing is sized before it is complete"

    # Its plan keeps it and adds nothing, before the wait after the failed try is over.
    unplanned.discard(ref)
    _sweep(client, goal)

    assert sizer.calls == [ref] and _link(ref)["size"] == "small"
    assert _task(tasks, ref) is not None and drafts["asked"] == [ref]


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
