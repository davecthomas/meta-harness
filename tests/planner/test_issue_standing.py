"""What moves an open issue with no task next is decided once (planner/issue_standing.py), and every reader agrees with
it: the needs, the stuck check, the Board and the goal's line.

2026-12-31: a goal took in two issues Muxxy could not make ready. For 25 minutes each card said "Queued: waiting for
its turn", the goal's line said that nothing waited on its owner, and no card offered a button. Three places had
worked out by themselves whether the issue moved, and they disagreed. These tests run without Postgres."""

import re
from pathlib import Path
from typing import Any

import pytest

from meta_harness.planner import (
    actions,
    board,
    goal_standing,
    issue_standing,
    needs,
    plan_pass,
    plans,
    progress,
    stuck,
)
from meta_harness.planner.issue_standing import (
    BUILD,
    GOAL,
    ISSUES,
    MOVERS,
    MUXXY,
    NOBODY,
    OUTSIDE,
    PERSON,
    PLANNING,
    START,
    Records,
)
from meta_harness.supervisor import failures

from .test_lifts import _held

ROOT = Path(__file__).resolve().parents[2]
REF = "mh:i-1"
NO_HOLD = ""
# A hold for its size that Muxxy lifts itself, while a try to split the issue is left (issue_standing.with_tries).
TRY_LEFT = "size, with a try left"
# The goals whose kind changes the answer: one that takes in its issues by its watch, one that asks nobody, and one
# that asks its owner.
GOALS: dict[str, dict[str, Any]] = {
    "takes_in": {"autonomy": "standard", "watch": {"since": "2026-12-01"}},
    "asks_nobody": {"autonomy": "yolo"},
    "asks_owner": {"autonomy": "standard"},
}
# What moves an issue with each kind of hold next in an active goal, and the need a person answers. A split issue's
# parts do its work, so it has no standing.
ANSWERS: dict[str, tuple[str, str] | None] = {
    NO_HOLD: (START, ""),
    "reread": (PERSON, "read_then_run"),
    "no_repo": (PERSON, "edit_issue"),
    "outsider": (PERSON, "read_then_run"),
    "access": (PERSON, "grant_github"),
    "outside": (OUTSIDE, ""),
    "copy": (PERSON, "remove_or_run"),
    "after_plan": (PLANNING, ""),
    "size": (PERSON, "split_or_run"),
    TRY_LEFT: (MUXXY, ""),
    "split": None,
    "by_plan": None,
    "person": (PERSON, "do_step"),
    "plan_problem": (PERSON, "edit_issue"),
}
# Where the kind of goal changes that answer: its owner plans again only in a goal that asks them.
BY_GOAL = {("asks_owner", "after_plan"): (PERSON, "plan_or_run")}
TABLE = [(goal, status, kind) for goal in GOALS for status in ("active", "paused") for kind in ANSWERS]


def _goal(kind: str = "asks_owner", status: str = "active", **fields: Any) -> dict[str, Any]:
    return {"id": "g-1", "status": status, "label": "mh:x", **GOALS[kind], **fields}


def _link(hold: str = NO_HOLD, **fields: Any) -> dict[str, Any]:
    if hold == TRY_LEFT:
        return _link("size", **{issue_standing.TRIES_AGAIN: "", **fields})
    link = _held(hold, REF) if hold else {"ref": REF, "state": "open", "task_id": None}
    if hold == "outside":
        link["held_system"] = "github_api"
    return {"repo": "o/r", "title": "Fix the login page", **link, **fields}


def _expected(goal: str, status: str, hold: str) -> tuple[str, str] | None:
    """The mover and the need for one row of the table. A paused goal is what holds each of its issues."""
    answer = BY_GOAL.get((goal, hold)) or ANSWERS[hold]
    return (GOAL, "") if answer and status == "paused" else answer


def test_the_table_has_every_kind_of_hold():
    assert set(ANSWERS) == {NO_HOLD, TRY_LEFT, *failures.HOLDS}, "say what moves an issue with the new hold"


@pytest.mark.parametrize(("goal", "status", "hold"), TABLE)
def test_what_moves_an_issue_with_no_task_next(goal: str, status: str, hold: str):
    found = issue_standing.of(_goal(goal, status), _link(hold))

    assert (found and (found.mover, found.action)) == _expected(goal, status, hold)
    if found:
        assert found.mover in MOVERS
        assert found.says and (found.system or not found.says.endswith(".")), "a card's line has no stop"
        assert found.said["text"].endswith(".")
        assert "queued" not in f"{found.says} {found.said['text']}".lower()


@pytest.mark.parametrize(
    ("fields", "why"),
    [
        ({"state": "closed"}, "it is closed"),
        ({"set_aside": "it was canceled"}, "its goal goes on without it"),
        ({"awaits_status": "Ready", "status_choice": "leave_out"}, "its owner left it out"),
        ({"split_into": ["mh:i-8"]}, "its parts do its work"),
        ({"task_id": "t-1"}, "its task has a standing of its own"),
    ],
)
def test_an_issue_that_is_no_open_work_has_no_standing(fields: dict[str, Any], why: str):
    assert issue_standing.of(_goal(), _link(**fields)) is None, why
    assert issue_standing.of(_goal(status="canceled"), _link()) is None, "its goal ended"


# The rest of what the records say, beside the hold and the kind of goal: the goal, the issue, the records, and the
# mover, the start of its sentence and what it names.
INTAKE = {"intake_at": "2026-12-31T10:00:00+00:00"}
WRITING = Records(step=plan_pass.DRAFT, run="t-plan", given=frozenset({REF}))
WRITTEN = Records(step=plan_pass.DECISION, run="t-plan", given=frozenset({REF}))
CASES = {
    "its intake is due": (_goal("takes_in"), _link("after_plan"), Records(), PLANNING, "Muxxy is planning", {"next_pass": True}),
    "a run is planning it": (
        _goal("takes_in", plan_task_id="t-plan", **INTAKE), _link("after_plan"), WRITING, PLANNING, "Muxxy is planning", {"run": "t-plan"},
    ),
    "a run is planning others": (
        _goal("takes_in", plan_task_id="t-plan", **INTAKE), _link("after_plan"), Records(step=plan_pass.DRAFT, run="t-plan"), PLANNING, "Muxxy is planning", {"run": ""},
    ),
    "its plan waits for approval": (
        _goal("takes_in", **INTAKE), _link("after_plan"), WRITTEN, PERSON, "This issue's plan waits for a decision.", {"action": "approve_plan", "run": "t-plan"},
    ),
    "another plan waits for approval": (
        _goal("takes_in", **INTAKE), _link("after_plan"), Records(step=plan_pass.DECISION, run="t-plan"), PERSON, "This issue is not in the plan", {"action": "approve_plan", "run": ""},
    ),
    "its goal is being planned": (_goal(status="planning"), _link(), Records(), PLANNING, "Muxxy is planning", {"next_pass": False}),
    "its open intake has no run yet": (
        _goal("takes_in", **INTAKE), _link("after_plan"), Records(step=plan_pass.STARTING), PLANNING, "Muxxy is planning", {"next_pass": True},
    ),
    "its goal's first run has not started": (
        _goal("takes_in", **INTAKE), _link("after_plan"), Records(step=plan_pass.FIRST_RUN), PLANNING, "Muxxy is planning", {"next_pass": True},
    ),
    "a run was given it again after a plan decided on it": (
        _goal("takes_in", plan_task_id="t-plan", **INTAKE), _link(), WRITING, PLANNING, "Muxxy is planning", {"run": "t-plan", "next_pass": False},
    ),
    "its goal is planned again": (_goal(status="planning"), _link("after_plan"), Records(), PLANNING, "Muxxy is planning", {}),
    "its goal waits for a choice": (
        _goal(status="planning"), _link(), Records(step=plan_pass.CHOICE), PERSON, "Some issues aren't ready.", {"action": "choose_issues"},
    ),
    "its goal has no money to plan": (
        _goal("takes_in", max_usd="5", spent_usd="5"), _link("after_plan"), Records(), GOAL, "Its goal is out of budget.", {},
    ),
    "its goal is out of budget": (_goal(status="budget_exhausted"), _link(), Records(), GOAL, "Its goal is out of budget.", {}),
    "its goal is stalled": (_goal(status="stalled"), _link(), Records(), GOAL, "Its goal is stalled.", {}),
    "a person's step while its goal is stalled": (_goal(status="stalled"), _link("copy"), Records(), PERSON, "This issue is the same work", {}),
    "a split try is left": (
        _goal(), _link(TRY_LEFT), Records(), MUXXY, "This issue is too large for one pull request. Muxxy splits it", {"next_pass": True},
    ),
    "it waits on another issue": (
        _goal(), _link(depends_on=["mh:i-2", "mh:i-3"]), Records({"mh:i-2": {"state": "open"}, "mh:i-3": {"state": "closed"}}), ISSUES,
        "This issue waits on another issue.", {"waits_for": ("mh:i-2",)},
    ),
    "it waits on a held issue": (
        _goal(), _link("plan_problem", held_cause="held_wait:mh:i-2"), Records(), ISSUES, "Muxxy could not plan this issue", {"waits_for": ("mh:i-2",), "next_pass": False},
    ),
    "its status is not the pick-up status": (
        _goal(), _link(awaits_status="Ready", tracker_status="Draft"), Records(), PERSON, "1 issue isn't in Ready.", {"action": "choose_issues"},
    ),
    "Muxxy refused it": (_goal(), _link(refused_reason="the issue has no ## acceptance checks"), Records(), PERSON, "", {"action": "open_issue"}),
    "Muxxy filed it and cannot start it": (_goal(), _link("no_repo", self_filed=True), Records(), NOBODY, "Muxxy doesn't know which repo", {}),
    "an outside system Muxxy knows": (_goal(), _link("outside"), Records(), OUTSIDE, "This issue waits on", {"system": "github_api", "next_pass": False}),
    "an outside system with no name": (_goal(), _link("outside", held_system=None), Records(), OUTSIDE, "This issue waits on", {"system": "", "next_pass": True}),
    "a hold with no recorded kind": (_goal(), _link(held_reason="something held it"), Records(), PERSON, "", {"action": "open_issue"}),
}  # fmt: skip


@pytest.mark.parametrize("case", CASES)
def test_the_records_beside_the_hold_change_what_moves_it(case: str):
    goal, link, records, mover, says, names = CASES[case]

    found = issue_standing.of(goal, link, records)

    assert found is not None and found.mover == mover
    assert found.said["text"].startswith(says)
    assert {name: getattr(found, name) for name in names} == names


@pytest.mark.parametrize("case", [case for case in CASES if CASES[case][2].run])
def test_an_issues_card_opens_the_run_its_standing_names(case: str):
    """The card once opened the run its standing names, and now the newest that planned it (board.page_of). An issue a
    person added to a plan they edited is on no run's record: its standing still names the run the plan came from."""
    goal, link, records, *_ = CASES[case]
    standing = issue_standing.of(goal, link, records)
    given = dict.fromkeys(records.given, "")
    run = plans.Run(records.run, plans.PLAN_RUN, None, given, (), records.given, records.run)

    for runs in ([run], []):
        [row] = board.place(goal, progress.issues_progress([link], [], [], (), goal, records), [], [], runs)
        assert standing and (row["opens"]["run"] or "") == standing.run
        assert row["opens"]["to"] == (f"/tasks/{standing.run}?issue=mh%3Ai-1" if standing.run else None)


def test_an_issue_of_a_goal_that_only_planned_waits_for_build_this_plan(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(issue_standing.goal_moves, "planned_only", lambda goal: True)
    monkeypatch.setattr(issue_standing.goal_moves, "stopped_after_stage", lambda goal: True)

    built = issue_standing.of(_goal(status="paused"), _link())
    asked = issue_standing.of(_goal(status="paused"), _link("copy"))

    assert built and (built.mover, built.says) == (BUILD, "Waits for Build this plan")
    assert asked and asked.mover == PERSON, "its owner's step comes first, and the needs ask for it"


def test_every_need_a_standing_names_is_one_the_needs_can_ask():
    """A person's step names the need that lifts it, so a page draws that need's button and works out none."""
    for goal in GOALS:
        for hold in ANSWERS:
            found = issue_standing.of(_goal(goal), _link(hold))
            assert found is None or (found.mover == PERSON) == bool(found.action)
            assert found is None or not found.action or found.action in actions.ASKS


# The Board column of each answer when no need asks about the issue, said here a second time so that a change to the
# Board's own map (board.NO_TASK_COLUMNS) is a decision and not a slip.
COLUMNS = {
    PLANNING: "running",
    MUXXY: "running",
    START: "queued",
    ISSUES: "queued",
    BUILD: "queued",
    GOAL: "queued",
    OUTSIDE: "queued",
    PERSON: "queued",
    NOBODY: "stopped",
}


def _readers(goal: dict[str, Any], link: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """What each reader says of a goal with this one issue and no task: the needs, the stuck check, the issue's row on
    the Board and the goal's line."""
    # A plan was approved, so no first intake is due, and every record is read as this test gives it.
    plan = {"version": 1, "status": "approved", "items": [], "issues": []}
    # A paused goal asks for nothing (needs.asks_of), as its list of needs and its Board read it.
    found = actions.for_goal(goal, [link], [], plan) if needs.asks_of(goal) else []
    monkeypatch.setattr(needs, "goal_rows", lambda goal: needs.GoalRows([link], plan, [], True, None))
    monkeypatch.setattr(needs, "of_goal", lambda goal, tasks, rows=None: found)
    monkeypatch.setattr(needs, "left_to_sysadmin", lambda goal, tasks: "")
    monkeypatch.setattr(goal_standing.owners, "access_of", lambda goal: "read")
    [row] = board.place(goal, progress.issues_progress([link], [], [], (), goal), [], found)
    return {
        "needs": found,
        "lifts_itself": actions.lifts_itself(goal, link),
        "still": stuck.still(goal, [link], [], found, Records({REF: link})),
        "row": row,
        "line": goal_standing.of_goal(goal, []),
    }


@pytest.mark.parametrize(("goal_kind", "status", "hold"), TABLE)
def test_every_reader_agrees_with_what_moves_the_issue(
    goal_kind: str, status: str, hold: str, monkeypatch: pytest.MonkeyPatch
):
    """It fails when a reader decides for itself again, as three of them did on 2026-12-31."""
    goal, link = _goal(goal_kind, status), _link(hold)
    standing = issue_standing.of(goal, link)
    read = _readers(goal, link, monkeypatch)
    row, line = read["row"], read["line"]
    asked = [need for need in read["needs"] if need.get("ref") == REF or REF in (need.get("issues") or [])]

    if standing is None:
        assert (read["lifts_itself"], read["still"], asked) == (False, [], [])
        assert "standing" not in row
        return
    # The needs: a person is asked exactly when the standing names a person, by the need it names.
    assert [need["action"] for need in asked] == ([standing.action] if standing.mover == PERSON else [])
    if status == "active":
        assert read["lifts_itself"] == (standing.mover in (PLANNING, MUXXY))
    assert not (read["lifts_itself"] and row["held_buttons"]), "a hold Muxxy lifts itself offers no button"
    # The stuck check: an issue no need asks about, and that nothing but a next pass moves.
    assert bool(read["still"]) == (status == "active" and standing.still and not asked)
    # The Board: its column, its line, its panel and its hold's sentence.
    assert row["column"] == ("attention" if asked else COLUMNS[standing.mover])
    assert row["says"] == (f"Needs you: {asked[0]['asks']}" if asked else standing.says)
    assert row["held_by_system"] == (standing.system or None)
    assert row["opens"]["said"] == standing.said and row["opens"]["run"] is None
    assert row["held_said"] == (standing.said if hold else None)
    assert "queued" not in row["says"].lower()
    assert "standing" not in row, "a page is served the answers and never the standing itself"
    # The goal's line.
    expected = {PLANNING: "moving", PERSON: "needs_you", OUTSIDE: "outside", GOAL: "held"}.get(standing.mover, "idle")
    assert line["state"] == expected
    if standing.mover == PLANNING:
        assert line["reason"] == "Muxxy is planning 1 issue"


def test_a_goal_whose_only_open_issue_is_being_planned_reads_as_moving(monkeypatch: pytest.MonkeyPatch):
    """The goal of 2026-12-31: its intake decides on an issue that waits for a plan. Its card is in Running, it says
    that Muxxy plans it, and its panel links the run that does."""
    goal = _goal("takes_in", plan_task_id="t-plan", **INTAKE)
    link = _link("after_plan")
    rows = progress.issues_progress([link], [], [], (), goal, WRITING)
    [row] = board.place(goal, rows, [], [])

    assert (row["column"], row["shown"], row["says"]) == ("running", "planning", "Muxxy is planning this issue")
    assert row["opens"]["said"]["text"] == "Muxxy is planning this issue. It runs once its plan is approved."
    assert row["opens"]["run"] == "t-plan" and row["opens"]["need_key"] is None
    assert row["held_buttons"] == [] and row["at_work"] is False

    waits = goal_standing.of("active", [], lambda: [], unstarted=lambda asked: [issue_standing.of(goal, link, WRITING)])
    assert (waits["state"], waits["moving"]) == ("moving", 1)


def test_the_stuck_check_says_nobody_moves_one_issue_while_the_rest_of_its_goal_moves():
    goal = _goal("takes_in")
    dead = _link("no_repo", ref="mh:i-9", self_filed=True)
    records = Records({REF: _link("after_plan"), "mh:i-9": dead})

    found = {ref: issue_standing.of(goal, link, records) for ref, link in records.links.items()}

    assert {ref: standing and standing.mover for ref, standing in found.items()} == {REF: PLANNING, "mh:i-9": NOBODY}
    assert board.NO_TASK_COLUMNS == COLUMNS


# Each file that reads what holds an issue, and what for. What moves the issue next, whether anything does and what its
# card says are issue_standing.py's to answer: a file here reads the hold to write it, to lift it or to announce it.
HOLD_READERS = {
    "events/announced.py": "names the event that announces a hold that changed",
    "events/types.py": "the schema of that event",
    "planner/actions.py": "the need, the words and the buttons for each kind of hold (LIFTS), which the standing names",
    "planner/aside.py": "which holds a goal that asks nobody goes on without",
    "planner/board.py": "which holds Fix with AI and a set-aside issue's button are offered for",
    "planner/close_removed.py": "keeps a person's step open when its issue leaves",
    "planner/first_changes.py": "which issues another may wait on",
    "planner/goal_edits.py": "which held issues a change of the goal's repos touches",
    "planner/intake.py": "which held issues an intake plans",
    "planner/issue_repo.py": "which held issues get a repo, and lifts that hold",
    "planner/issue_standing.py": "says what moves an issue next",
    "planner/label_watch.py": "which held issues wait for a repo when the goal's repos change",
    "planner/link_changes.py": "announces a hold that changed",
    "planner/needs.py": "which goals wait on the GitHub permission, in SQL",
    "planner/overview_activity.py": "which hold an event recorded, for its line in Activity",
    "planner/plan_holds.py": "writes and lifts the plan's holds",
    "planner/plan_issue_again.py": "frees an issue of its hold for a planning run, and puts it back",
    "planner/refresh.py": "reads an issue again after an outsider's edit",
    "planner/service.py": "which issues a person works on now, for a plan",
    "planner/sizing_api.py": "refuses an answer to an issue that waits for none",
    "planner/splits.py": "whether an issue was split, and by whom",
    "planner/store.py": "the table's owner",
    "planner/sweep.py": "writes and lifts holds",
    "planner/taking_in.py": "writes and lifts holds as an issue joins",
    "planner/tracker_replies.py": "tells the tracker of each kind of hold once",
    "planner/undo_split.py": "lifts a split's hold",
    "signals.py": "tells the pages of a hold that changed",
    "supervisor/failures.py": "the kinds of hold, and the one reader of a recorded one",
}


def test_no_other_file_works_out_where_an_issue_stands_from_its_hold():
    """A new reader of a hold is how three answers to one question came about: read issue_standing.of, or the row's
    served column, line and panel. A file that must read the hold for something else is named here with why."""
    source = ROOT / "src" / "meta_harness"
    found = {
        path.relative_to(source).as_posix()
        for path in source.rglob("*.py")
        if re.search(r"\bheld_kind\b|\bhold_of\(", path.read_text())
    }

    assert found - set(HOLD_READERS) == set(), "read issue_standing.of in place of the hold, or say here why not"
    assert set(HOLD_READERS) - found == set(), "these no longer read a hold: take them off the list"
    # The readers that once answered for themselves ask the one function.
    for name in ("actions.py", "board.py", "goal_standing.py", "needs.py", "progress.py", "updates.py"):
        assert "issue_standing." in (source / "planner" / name).read_text(), name


def test_queued_is_said_only_of_an_issue_whose_task_waits_to_start():
    """The Board once fell through to "Queued: waiting for its turn" for any open issue that nothing else explained."""
    said = (ROOT / "src" / "meta_harness" / "planner" / "board.py").read_text()
    assert said.count('"Queued: waiting for its turn"') == 1
    row = {"ref": REF, "state": "open", "depends_on": [], "task_id": "t-1", "task_status": "queued"}

    assert board.says(row, "queued", {}, None, None, False, None, set()) == "Queued: waiting for its turn"
    without = {**row, "task_id": None, "task_status": None}
    for standing in (None, issue_standing.of(_goal(), _link())):
        line = board.says({**without, "standing": standing}, "queued", {}, None, None, False, None, set())
        assert "queued" not in line.lower()
