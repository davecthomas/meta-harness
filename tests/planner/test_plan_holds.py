# Created by Muxxy in run t-54e8bcd6b1aa:run-2 on harness:pi-careful/claude:claude-opus-5-5.

"""An intake's plan with a problem the planner did not fix holds only the issue it is about, goes on with the rest,
and keeps taking in new issues (docs/technical-design.md, "The intake"; planner/plan_holds.py)."""

import dataclasses

import pytest

from meta_harness import db, errors, migrations, said
from meta_harness.planner import actions, goal_changes, intake, needs, plan_holds, planning, plans, splits, store

from . import test_intake
from .test_intake import (
    CHECKS,
    _approve,
    _ends,
    _joins,
    _made,
    _plan_issues,
    _planning,
    _sweep,
    _turn_of_plan,
    _work_tasks,
)
from .test_label_watch import _goal, _link, _turn
from .test_planner import OPERATOR, REPO, _label, _number, migrated, registry  # noqa: F401

pytestmark = pytest.mark.db
# The intake's fixtures: its tracker, tasks and client, a budget that stops, and YOLO offered.
parts, client = test_intake.parts, test_intake.client
budgets_stop, yolo_offered = test_intake.budgets_stop, test_intake.yolo_offered
# What the planner keeps writing for an issue: a decision the plan cannot use.
WHY = "doesn't say whether to keep"
# The problem of a wait on a name no plan has, which the sweep lifts once.
UNKNOWN = "which isn't a task in this plan or an issue Muxxy can find"


def _broken(ref):
    return ("issue_planned", {"ref": ref, "decision": "maybe"})


def _unknown(ref):
    return ("issue_planned", {"ref": ref, "decision": "keep", "depends_on": ["nowhere"]})


def _two_join(client, tracker, label):
    """Two issues labeled before the goal's next look, so one intake plans both."""
    first = tracker.add(REPO, _number(), body=CHECKS, labels=[label], title="Fix the login page")
    second = tracker.add(REPO, _number(), body=CHECKS, labels=[label], title="Fix the logout page")
    _turn(client.app)
    return first, second


def _latest(goal):
    with db.session(autocommit=True) as conn:
        return plans.latest(conn, goal["id"])


def _asked(goal):
    return [n["action"] for n in needs.of_goal(_goal(goal["id"]), [])]


def _released(events):
    """The refs of the `issue_released` events, in the order sent."""
    return [payload["ref"] for name, payload in events.events if name == "issue_released"]


def _held_for_its_problem(ref, why=WHY):
    link = _link(ref)
    assert link["held_kind"] == plan_holds.HOLD, link
    assert link["held_reason"].startswith(plan_holds.OPENING) and why in link["held_reason"], link["held_reason"]
    assert link["task_id"] is None and link["planned_at"] is None


def test_below_yolo_the_sound_part_asks_its_owner_and_the_issue_with_the_problem_is_held(client, parts):
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)
    first, second = _two_join(client, tracker, label)
    [run] = _planning(tasks, goal)
    assert set(_plan_issues(goal)) == {first, second}

    _ends(events, run, [_broken(first)])
    _turn_of_plan(client, goal)

    plan = _latest(goal)
    assert plan["invalid"] == [], plan["invalid"]
    assert [i["ref"] for i in plan["issues"]] == [second], "the sound part goes on without the held issue"
    _held_for_its_problem(first)
    assert "approve_plan" in _asked(goal), "the owner is asked to approve the sound part"
    assert len(_planning(tasks, goal)) == 1, "no planning run plans the held issue again"

    # The held issue's card says why and offers Plan again.
    link = _link(first)
    assert not actions.lifts_itself(_goal(goal["id"]), link)
    view = actions.held_view(link)
    assert view["held_kind"] == plan_holds.HOLD and "plan_again_issue" in view["held_buttons"], view
    text = said.held_text(plan_holds.HOLD, reason=link["held_reason"])
    assert text.startswith("Muxxy could not plan this issue: ") and WHY in text, text
    assert text.endswith("Edit the issue, or press Plan again.")
    fixed = f"{said.HELD[plan_holds.HOLD].what} {said.HELD[plan_holds.HOLD].next}"
    assert not said.breaks(fixed), said.breaks(fixed)

    _approve(client, goal)
    _sweep(client, goal)
    assert _work_tasks(tasks, goal) == {second}, "the other issue starts"
    _held_for_its_problem(first)


def test_at_yolo_after_its_planning_runs_muxxy_approves_the_sound_part_and_plans_the_next_issue(client, parts):
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label, autonomy="yolo")
    first, second = _two_join(client, tracker, label)

    ended: set[str] = set()
    for _ in range(8):
        for run in _planning(tasks, goal):
            if run["id"] not in ended:
                ended.add(run["id"])
                _ends(events, run, [_broken(first)])
        _turn_of_plan(client, goal)
        if _goal(goal["id"])["intake_at"] is None:
            break
    after = _goal(goal["id"])
    assert after["intake_at"] is None and after["status"] == "active", "Muxxy approved the sound part"
    assert len(_planning(tasks, goal)) == 3, "YOLO planned it again twice first"
    _held_for_its_problem(first)

    _sweep(client, goal)
    assert _work_tasks(tasks, goal) == {second}

    third = _joins(client, tracker, label)
    later = [t for t in _planning(tasks, goal) if t["id"] not in ended]
    assert len(later) == 1 and _plan_issues(goal) == [third], "the next labeled issue is planned, alone"


def test_a_plan_whose_only_issue_has_the_problem_holds_it_ends_the_intake_and_plans_the_next(client, parts):
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)
    ref = _joins(client, tracker, label)
    [run] = _planning(tasks, goal)

    _ends(events, run, [_broken(ref)])
    _turn_of_plan(client, goal)

    _held_for_its_problem(ref)
    assert _goal(goal["id"])["intake_at"] is None, "the intake ended"
    assert "approve_plan" not in _asked(goal)

    nxt = _joins(client, tracker, label)
    [later] = [t for t in _planning(tasks, goal) if t["id"] != run["id"]]
    assert _plan_issues(goal) == [nxt]
    assert _goal(goal["id"])["plan_task_id"] == later["id"]
    _held_for_its_problem(ref)


def _held_alone(client, parts, broken=_broken, why=WHY):
    """A watching goal whose one issue is held for its plan's problem, with no intake open."""
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)
    ref = _joins(client, tracker, label)
    [run] = _planning(tasks, goal)
    _ends(events, run, [broken(ref)])
    _turn_of_plan(client, goal)
    _held_for_its_problem(ref, why)
    return goal, ref


def test_no_sweep_plans_the_held_issue_until_its_text_changes(client, parts):
    _, tracker, tasks = parts
    goal, ref = _held_alone(client, parts)

    for _ in range(10):
        _sweep(client, goal)
        _turn(client.app)
    assert len(_planning(tasks, goal)) == 1, "ten sweeps start no planning run for it"
    _held_for_its_problem(ref)

    tracker.issues[ref].body = CHECKS + "\n\nIt waits on nothing."
    _sweep(client, goal)

    assert len(_planning(tasks, goal)) == 2, "its new text is planned"
    assert _plan_issues(goal) == [ref]
    assert _link(ref)["held_kind"] == "after_plan"


def test_plan_again_on_the_held_issue_plans_it(client, parts):
    _, _, tasks = parts
    goal, ref = _held_alone(client, parts)

    pressed = client.post(f"/v1/goals/{goal['id']}/issues/{ref.replace('#', '%23')}/plan-again", headers=OPERATOR)

    assert pressed.status_code == 200 and pressed.json()["lifted"] is True, pressed.text
    [_, again] = _planning(tasks, goal)
    assert _plan_issues(goal) == [ref]
    assert "could not plan before" in again["description"]
    assert _link(ref)["held_kind"] != plan_holds.HOLD


def _plan_again(client, goal, ref):
    return client.post(f"/v1/goals/{goal['id']}/issues/{ref.replace('#', '%23')}/plan-again", headers=OPERATOR)


def test_plan_again_whose_run_is_refused_puts_the_hold_back(client, parts, monkeypatch):
    _, _, tasks = parts
    goal, ref = _held_alone(client, parts)

    def refused(*args, **kwargs):
        raise errors.NotNow("this goal has spent its budget")

    monkeypatch.setattr(planning, "start", refused)
    pressed = _plan_again(client, goal, ref)

    assert pressed.status_code == 200 and pressed.json()["lifted"] is False, pressed.text
    assert pressed.json()["said"][-1] == plan_holds.kept(ref)
    assert "spent its budget" in pressed.json()["said"][0]
    _held_for_its_problem(ref)
    assert len(_planning(tasks, goal)) == 1

    _sweep(client, goal)
    _held_for_its_problem(ref)


def test_plan_again_that_starts_no_run_puts_the_hold_back(client, parts, monkeypatch):
    goal, ref = _held_alone(client, parts)

    async def started_none(*args, **kwargs):
        return None

    monkeypatch.setattr(planning, "start", started_none)
    pressed = _plan_again(client, goal, ref)

    assert pressed.status_code == 200 and pressed.json()["lifted"] is False, pressed.text
    assert pressed.json()["said"] == [plan_holds.kept(ref)]
    _held_for_its_problem(ref)


def test_plan_again_whose_change_is_not_saved_puts_the_hold_back(client, parts, monkeypatch):
    goal, ref = _held_alone(client, parts)

    def unsaved(*args, **kwargs):
        raise errors.OutsideError("the database did not answer")

    monkeypatch.setattr(goal_changes, "add", unsaved)
    pressed = _plan_again(client, goal, ref)

    assert pressed.status_code >= 500, pressed.text
    _held_for_its_problem(ref)


def test_plan_again_while_another_intake_drafts_keeps_the_hold(client, parts):
    _, tracker, tasks = parts
    goal, ref = _held_alone(client, parts)
    label = _goal(goal["id"])["label"]
    nxt = _joins(client, tracker, label)
    assert _plan_issues(goal) == [nxt], "another intake drafts, without the held issue"

    pressed = _plan_again(client, goal, ref)

    assert pressed.status_code == 200 and pressed.json()["lifted"] is False, pressed.text
    assert pressed.json()["said"] == [plan_holds.kept(ref)]
    _held_for_its_problem(ref)
    assert _plan_issues(goal) == [nxt]

    _sweep(client, goal)
    _held_for_its_problem(ref)
    assert len(_planning(tasks, goal)) == 2, "no planning run plans the held issue"


def test_restore_leaves_an_issue_that_changed_since_plan_again_lifted_its_hold(client, parts):
    goal, ref = _held_alone(client, parts)
    why = _link(ref)["held_reason"]

    def restored(change: str) -> tuple[bool, tuple]:
        with db.session(autocommit=True) as conn:
            lifted = plan_holds.lift(conn, goal["id"], ref)
            assert [(hold.ref, hold.reason) for hold in lifted] == [(ref, why)]
            conn.execute(f"UPDATE planner.issue_link SET {change} WHERE ref = %s", (ref,))
            back = plan_holds.restore(conn, goal["id"], lifted) == [ref]
            row = conn.execute(
                "SELECT held_kind, held_reason FROM planner.issue_link WHERE ref = %s", (ref,)
            ).fetchone()
            conn.execute(
                "UPDATE planner.issue_link SET held_kind = %s, held_reason = %s, dropped = false WHERE ref = %s",
                (plan_holds.HOLD, why, ref),
            )
        return back, row

    assert restored("held_kind = 'person', held_reason = 'Sign the contract.'") == (
        False,
        ("person", "Sign the contract."),
    ), "another hold stays"
    assert restored("dropped = true") == (False, (None, None)), "an issue removed from the goal stays out"
    assert restored(f"held_kind = '{plan_holds.UNPLANNED}', held_reason = 'Muxxy is planning it.'") == (
        True,
        (plan_holds.HOLD, why),
    ), "the sweep's own hold gives way"


def test_a_split_issue_is_held_for_the_problem_of_its_part():
    split, kept_ref, other = (f"github:{REPO}#{n}" for n in (1, 2, 3))
    plan = {
        "issues": [{"ref": r, "repo": REPO, "title": "Fix it"} for r in (split, kept_ref, other)],
        "items": [
            {"ref": split, "decision": plans.SPLIT, "replaced_by": ["a", "b"]},
            {"ref": kept_ref, "decision": plans.KEEP, "replaced_by": []},
            {"ref": other, "decision": plans.KEEP, "replaced_by": []},
        ],
    }
    found = [
        plans.Problem(["b"], "b", '"Part b" waits on something that isn\'t in the plan. Say what it waits on.'),
        plans.Problem([kept_ref], kept_ref, f"{kept_ref} names no repo."),
    ]

    reasons = plan_holds._reasons(plan, found, {other: "It waits on #1."})

    assert reasons[split] == plan_holds.reason(found[0].plain), "the split issue takes its part's problem"
    assert reasons[kept_ref] == plan_holds.reason(found[1].plain)
    assert reasons[other] == plan_holds.reason("It waits on #1."), "one left out with it says why"


def test_the_words_said_when_the_hold_stays_read_simply():
    assert not said.breaks(plan_holds.kept(f"github:{REPO}#12"))


def test_a_held_issue_whose_text_is_the_same_stays_held_and_one_that_changed_lifts(client, parts):
    events, tracker, _ = parts
    goal, ref = _held_alone(client, parts)
    issue = tracker.issues[ref]

    assert plan_holds.still_held(goal["id"], issue, events), "the first sweep keeps its text's hash"
    assert plan_holds.still_held(goal["id"], issue, events), "the same text stays held"
    changed = dataclasses.replace(issue, title="Fix the login page, again")
    assert _released(events) == []
    assert not plan_holds.still_held(goal["id"], changed, events)
    assert _released(events) == [ref]
    with db.session(autocommit=True) as conn:
        row = conn.execute("SELECT held_kind, held_text_hash FROM planner.issue_link WHERE ref = %s", (ref,)).fetchone()
        assert row == (None, None)
        assert intake.refs(conn, _goal(goal["id"]), intake.most()) == [ref], "the next intake plans it"


def test_a_plan_that_cannot_be_approved_for_another_reason_still_waits(monkeypatch):
    goal = {"id": "g-1", "watch": {"repos": [REPO]}, "repos": [REPO], "intake_at": "2025-01-01T00:00:00+00:00"}
    monkeypatch.setattr(intake, "opened_at", lambda goal: goal["intake_at"])
    monkeypatch.setattr(intake, "starting", lambda goal, plan: False)
    issues = [{"ref": f"github:{REPO}#1", "repo": REPO, "title": "Fix it"}]
    items = [{"ref": f"github:{REPO}#1", "decision": "keep", "depends_on": ["nowhere"], "replaced_by": []}]
    found = plans.problems([], [REPO], [plans.clean_item(i) for i in items], issues, intake=True)
    plan = {"drafts": [], "items": items, "issues": issues, "invalid": [p.model for p in found]}

    assert plan_holds.due(goal, plan)
    assert not plan_holds.due(goal, {**plan, "invalid": [*plan["invalid"], "draft a: too large for one run"]})
    assert not plan_holds.due({**goal, "watch": None}, plan), "only a watching goal's intake goes on"
    assert not plan_holds.due({**goal, "plan_task_id": "t-1"}, plan), "not while a planning run drafts"


def test_the_reason_names_the_problem_in_one_sentence():
    reason = plan_holds.reason('"Fix it" waits on something that isn\'t in the plan. Say what it waits on.')
    assert reason == plan_holds.OPENING + '"Fix it" waits on something that isn\'t in the plan.'
    assert plan_holds.problem(reason) == '"Fix it" waits on something that isn\'t in the plan'
    assert plan_holds.problem(plan_holds.OPENING + "The plan has no tasks.") == "the plan has no tasks"


def test_a_hold_for_an_unknown_wait_lifts_on_the_sweep_and_the_next_intake_plans_it(client, parts):
    events, _, tasks = parts
    goal, ref = _held_alone(client, parts, _unknown, UNKNOWN)
    assert "in this plan" in _link(ref)["held_reason"]

    _sweep(client, goal)

    assert len(_planning(tasks, goal)) == 2, "no text change and no press, yet it is planned"
    assert _plan_issues(goal) == [ref]
    assert _link(ref)["held_kind"] == plan_holds.UNPLANNED
    [_, run] = _planning(tasks, goal)
    _ends(events, run, [("issue_planned", {"ref": ref, "decision": "keep"})])
    _turn_of_plan(client, goal)
    assert _link(ref)["held_kind"] != plan_holds.HOLD, "a wait that is met leaves no problem"


def test_an_issue_held_again_for_the_same_unknown_wait_stays_held(client, parts):
    events, _, tasks = parts
    goal, ref = _held_alone(client, parts, _unknown, UNKNOWN)
    _sweep(client, goal)
    [_, run] = _planning(tasks, goal)
    _ends(events, run, [_unknown(ref)])
    _turn_of_plan(client, goal)
    _held_for_its_problem(ref, UNKNOWN)

    for _ in range(5):
        _sweep(client, goal)
        _turn(client.app)

    assert len(_planning(tasks, goal)) == 2, "no later sweep plans it"
    _held_for_its_problem(ref, UNKNOWN)


def test_a_hold_for_another_plan_problem_stays_held_across_sweeps(client, parts):
    _, _, tasks = parts
    goal, ref = _held_alone(client, parts)

    for _ in range(5):
        _sweep(client, goal)
        _turn(client.app)

    assert len(_planning(tasks, goal)) == 1
    _held_for_its_problem(ref)


def _two_held_by_a_wait(client, parts):
    """Two issues in one intake: the first waits on a name nothing has, the second on the first. Both are held."""
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)
    first, second = _two_join(client, tracker, label)
    [run] = _planning(tasks, goal)
    _ends(
        events,
        run,
        [
            ("issue_planned", {"ref": first, "decision": "keep", "depends_on": ["nowhere"]}),
            ("issue_planned", {"ref": second, "decision": "keep", "depends_on": [first]}),
        ],
    )
    _turn_of_plan(client, goal)
    return goal, first, second


def _cause(ref):
    with db.session(autocommit=True) as conn:
        return conn.execute("SELECT held_cause FROM planner.issue_link WHERE ref = %s", (ref,)).fetchone()[0]


def _need_of(goal, ref):
    return next((n for n in needs.of_goal(_goal(goal["id"]), []) if n["ref"] == ref), None)


def test_an_issue_held_for_a_wait_on_an_unknown_name_names_it_and_asks_to_plan_again(client, parts):
    goal, first, _ = _two_held_by_a_wait(client, parts)
    link = _link(first)

    text = actions.held_view(link)["held_said"]["text"]

    assert text == (
        'Muxxy could not plan this issue: it waits on "nowhere", which isn\'t a task in this plan or an issue '
        "Muxxy can find. Press Plan again."
    )
    assert first not in text and splits.short(first) not in text, "the card does not name its own issue"
    assert actions.held_view(link)["held_buttons"] == ["plan_again_issue", "open_issue"]
    need = _need_of(goal, first)
    assert need["asks"] == "Plan again", need


def test_an_issue_held_because_it_waits_on_a_held_issue_names_it_and_asks_nothing(client, parts):
    goal, first, second = _two_held_by_a_wait(client, parts)
    link = _link(second)
    assert _cause(second) == plan_holds.HELD_WAIT + first

    view = actions.held_view(link)
    key = splits.short(first)

    assert view["held_said"]["text"] == (
        f"Muxxy could not plan this issue: it waits on {key}, which is on hold. It moves once {key} does."
    )
    assert view["held_buttons"] == [] and view["lifted_by"] is None
    assert _need_of(goal, second) is None, "it is not in Needs attention"
    assert all(n["ref"] != second for n in needs.of_goal(_goal(goal["id"]), []))


def test_plan_again_on_the_held_issue_lifts_the_hold_of_the_issue_that_waits_on_it(client, parts):
    goal, first, second = _two_held_by_a_wait(client, parts)

    pressed = _plan_again(client, goal, first)

    assert pressed.status_code == 200, pressed.text
    assert _link(second)["held_kind"] != plan_holds.HOLD
    assert _cause(second) is None


def test_a_plan_problem_of_another_kind_still_asks_to_edit_the_issue(client, parts):
    goal, ref = _held_alone(client, parts)
    link = _link(ref)

    text = actions.held_view(link)["held_said"]["text"]

    assert text.endswith("Edit the issue, or press Plan again.")
    need = _need_of(goal, ref)
    assert need["asks"] == "Edit the issue" and need["action"] == "edit_issue", need


def _in_a_chain(client, parts, count=2):
    """A watching goal's issues, each held: the first for a problem of its own, and each other one because it waits on
    the one before it. No intake is open."""
    events, tracker, tasks = parts
    label = _label()
    goal = _made(client, label)
    refs = [
        tracker.add(REPO, _number(), body=CHECKS, labels=[label], title=f"Fix page {n}") for n in range(1, count + 1)
    ]
    _turn(client.app)
    [run] = _planning(tasks, goal)
    waits = [
        ("issue_planned", {"ref": ref, "decision": "keep", "depends_on": [before]})
        for before, ref in zip(refs, refs[1:])
    ]
    _ends(events, run, [_broken(refs[0]), *waits])
    _turn_of_plan(client, goal)
    assert [_cause(ref) for ref in refs] == [None, *(plan_holds.HELD_WAIT + ref for ref in refs[:-1])]
    return goal, refs


def _holds(refs):
    """What each issue's link records of its hold, for a test that it is put back whole."""
    with db.session(autocommit=True) as conn:
        return conn.execute(
            "SELECT ref, held_kind, held_reason, held_cause, hold_auto_lifted FROM planner.issue_link "
            "WHERE ref = ANY(%s) ORDER BY ref",
            (refs,),
        ).fetchall()


def _closes(client, parts, goal, ref):
    parts[1].issues[ref].state = "closed"
    # Its close is recorded in this sweep, which took in the goal's issues before it.
    _sweep(client, goal)


def _is_removed(client, parts, goal, ref):
    dropped = client.delete(f"/v1/goals/{goal['id']}/issues/{ref.replace('#', '%23')}", headers=OPERATOR)
    assert dropped.status_code == 200, dropped.text


def _moves_to_another_goal(client, parts, goal, ref):
    _is_removed(client, parts, goal, ref)
    other = _made(client, _label())
    with db.session(autocommit=True) as conn:
        assert store.add_refs(conn, other["id"], [(ref, REPO)], picked=False) == [ref]
        # Held there for a problem of its own, which is no reason to hold an issue of this goal.
        assert plan_holds.hold(conn, other["id"], {ref: plan_holds.reason(WHY)}) == [ref]


def _has_its_hold_lifted(client, parts, goal, ref):
    # By a path that knows nothing of the issues that wait on it.
    with db.session(autocommit=True) as conn:
        store.set_link_held(conn, ref, None)


@pytest.mark.parametrize("ends", [_closes, _is_removed, _moves_to_another_goal, _has_its_hold_lifted])
def test_an_issue_held_for_a_wait_is_freed_and_planned_once_the_issue_it_waits_on(client, parts, ends):
    events, _, tasks = parts
    goal, (first, second) = _in_a_chain(client, parts)
    for _ in range(3):
        _sweep(client, goal)
    assert len(_planning(tasks, goal)) == 1 and _released(events) == [], "the wait is not over"
    why = _link(second)["held_reason"]

    ends(client, parts, goal, first)
    _sweep(client, goal)

    assert _link(second)["held_kind"] == plan_holds.UNPLANNED and _cause(second) is None
    assert len(_planning(tasks, goal)) == 2 and second in _plan_issues(goal), "the same sweep starts its planning run"
    sent = [payload for name, payload in events.events if name == "issue_released"]
    assert sent == [{"ref": second, "goal_id": goal["id"], "held_reason": why}]


def test_a_chain_of_three_is_freed_in_one_sweep(client, parts):
    events, _, _ = parts
    goal, (first, second, third) = _in_a_chain(client, parts, 3)
    _closes(client, parts, goal, first)
    assert [_link(ref)["held_kind"] for ref in (second, third)] == [plan_holds.HOLD] * 2

    _sweep(client, goal)

    assert [_link(ref)["held_kind"] for ref in (second, third)] == [plan_holds.UNPLANNED] * 2
    assert set(_plan_issues(goal)) == {second, third}
    assert _released(events) == [second, third]


def test_an_issue_whose_own_text_changed_frees_the_ones_that_wait_on_it(client, parts):
    events, tracker, _ = parts
    goal, (first, second) = _in_a_chain(client, parts)
    _sweep(client, goal)

    tracker.issues[first].body = CHECKS + "\n\nKeep the old page."
    _sweep(client, goal)

    assert set(_plan_issues(goal)) == {first, second}
    assert _released(events) == [first, second]


def test_plan_again_that_plans_the_issue_says_each_hold_that_lifted_once(client, parts):
    events, _, _ = parts
    goal, refs = _in_a_chain(client, parts, 3)

    pressed = _plan_again(client, goal, refs[0])

    assert pressed.status_code == 200 and pressed.json()["lifted"] is True, pressed.text
    assert set(_plan_issues(goal)) == set(refs)
    assert _released(events) == refs
    assert all(_link(ref)["held_kind"] != plan_holds.HOLD and _cause(ref) is None for ref in refs)


@pytest.mark.parametrize("fails", ["starts no run", "says why", "raises"])
def test_plan_again_that_starts_no_run_puts_back_every_hold_it_lifted(client, parts, monkeypatch, fails):
    events, _, tasks = parts
    goal, refs = _in_a_chain(client, parts, 3)
    before = _holds(refs)

    async def start(*args, **kwargs):
        if fails == "says why":
            raise errors.NotNow("this goal has spent its budget")

    def unsaved(*args, **kwargs):
        raise errors.OutsideError("the database did not answer")

    monkeypatch.setattr(planning, "start", start)
    if fails == "raises":
        monkeypatch.setattr(goal_changes, "add", unsaved)
    pressed = _plan_again(client, goal, refs[0])

    assert pressed.status_code >= 500 or pressed.json()["lifted"] is False, pressed.text
    assert _holds(refs) == before, "the same reasons and causes"
    assert _released(events) == [], "no event names an issue that is still held"
    _sweep(client, goal)
    assert _holds(refs) == before and len(_planning(tasks, goal)) == 1


def test_a_hold_put_back_keeps_that_the_sweep_had_lifted_it_once(client, parts, monkeypatch):
    events, _, tasks = parts
    goal, ref = _held_alone(client, parts, _unknown, UNKNOWN)
    _sweep(client, goal)
    [_, run] = _planning(tasks, goal)
    _ends(events, run, [_unknown(ref)])
    _turn_of_plan(client, goal)
    before = _holds([ref])
    assert before[0][3:] == (plans.UNKNOWN_WAIT, True)

    async def started_none(*args, **kwargs):
        return None

    with monkeypatch.context() as patched:
        patched.setattr(planning, "start", started_none)
        assert _plan_again(client, goal, ref).json()["lifted"] is False

    assert _holds([ref]) == before
    _sweep(client, goal)
    assert len(_planning(tasks, goal)) == 2, "no sweep plans it unasked a second time"


def test_the_holds_of_the_issues_a_run_was_given_stay_lifted_when_plan_again_puts_the_rest_back(
    client, parts, monkeypatch
):
    events, _, _ = parts
    goal, (first, second) = _in_a_chain(client, parts)
    monkeypatch.setattr(plan_holds, "in_run", lambda conn, goal_id, ref: ref == second)

    async def started_none(*args, **kwargs):
        return None

    monkeypatch.setattr(planning, "start", started_none)
    assert _plan_again(client, goal, first).json()["lifted"] is False

    _held_for_its_problem(first)
    assert _link(second)["held_kind"] != plan_holds.HOLD, "a run plans it now"
    assert _released(events) == [second]


def test_the_card_of_a_wait_on_a_held_issue_reads_the_issue_from_the_cause():
    link = {
        "ref": "jira:VL-2",
        "state": "open",
        "held_kind": plan_holds.HOLD,
        "held_reason": plan_holds.reason("it waits on Fix the login page, which is on hold"),
        "held_cause": plan_holds.HELD_WAIT + "jira:VL-1",
    }

    view = actions.held_view(link)

    assert view["held_said"]["text"].endswith("It moves once VL-1 does.")
    assert "Plan again" not in view["held_said"]["text"]
    assert view["held_buttons"] == [] and view["lifted_by"] is None


def test_the_cause_an_earlier_hold_left_says_nothing_of_a_hold_of_another_kind():
    for cause in (plan_holds.HELD_WAIT + "jira:VL-1", plans.UNKNOWN_WAIT):
        link = {"ref": "jira:VL-2", "state": "open", "held_kind": "size", "held_reason": "it is too large for one run"}
        assert actions.held_view({**link, "held_cause": cause}) == actions.held_view(link)
        need = {"action": "edit_issue", "ref": "jira:VL-2", "task_id": ""}
        assert actions.asks(need, {}, None, {**link, "held_cause": cause}) == actions.ASKS["edit_issue"]


OLDER = migrations.PACKAGE_DIR / "planner" / "migrations" / "0137_lift_waits_with_no_cause.sql"


def test_the_migration_lifts_an_older_wait_that_has_no_cause_and_the_next_intake_plans_it(client, parts):
    _, _, tasks = parts
    goal, (first, second, third) = _in_a_chain(client, parts, 3)
    # As a hold was recorded before a wait had a cause: the issue it waits on named by its title alone.
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.issue_link SET held_cause = NULL, held_text_hash = 'x', held_reason = %s WHERE ref = %s",
            (plan_holds.reason("it waits on Fix page 1, which is on hold"), second),
        )
    kept = _holds([first, third])

    with db.session(autocommit=True) as conn:
        conn.execute(OLDER.read_text().encode())

    assert _holds([second]) == [(second, None, None, None, False)]
    assert _holds([first, third]) == kept, "a wait with a cause and a problem of another kind stay held"
    with db.session(autocommit=True) as conn:
        text_hash = conn.execute("SELECT held_text_hash FROM planner.issue_link WHERE ref = %s", (second,)).fetchone()
    assert text_hash == (None,)

    _sweep(client, goal)

    assert len(_planning(tasks, goal)) == 2 and second in _plan_issues(goal), "the next intake plans it again"
    _held_for_its_problem(first)
