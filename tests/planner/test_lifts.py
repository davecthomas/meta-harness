# Created by the meta-harness in run t-4fc68a0b77cf:run-1 on harness:pi-careful/claude:claude-opus-5-5.

"""Each kind of hold asks for the one action that lifts it (planner/actions.py LIFTS), and its card says it in one
served sentence (said.py HELD), with the recorded reason under Details."""

import pytest

from meta_harness import said
from meta_harness.planner import actions
from meta_harness.supervisor import failures

ACTIVE = {"id": "g-1", "status": "active", "label": "mh:x", "autonomy": "standard"}
# What a sweep records for each kind (planner/sweep.py, planner/taking_in.py, store.py).
REASONS = {
    "size": "it is too large for one run, and Muxxy could not split it: busy. Press Split, or Run as one task",
    "gaps": "Muxxy could not fill in what it lacks: busy. It tries again at 10:20 UTC, or you can add it yourself",
    "access": (
        "it changes .github/workflows/ci.yml, and Muxxy may not change a workflow file: dave@example.com's GitHub "
        "connection was made without that permission. Press Reconnect GitHub in Settings"
    ),
    "outside": "it changes .github/workflows/ci.yml, and whether Muxxy may change a workflow file could not be read",
    "reread": "dave@example.com, who has no write access to o/r, changed it after an operator read it",
    "outsider": "opened by dave@example.com, who has no write access to o/r: read the issue, then use Run anyway",
    "no_repo": "it names none of the goal's repos (o/r, o/s): add a line `Repo: <owner/name>`",
    "copy": "it is the same work as #3, which this goal already has",
    "after_plan": "it joined the goal after its plan was approved, so the plan does not cover it",
    "split": "split into #8 and #9",
    "by_plan": "the plan split it into two tasks",
    "person": "Needs a person: grant the GitHub App the code scanning permission.",
    "plan_problem": 'Muxxy could not plan it: "Fix the login page" waits on something that isn\'t in the plan.',
}
# A person's answer lifts these: each gets one need, about the issue, with the action that lifts it. Muxxy lifts the
# rest itself, or no answer of a person's does (gaps, which an earlier release wrote: the next sweep holds the issue for
# a plan instead).
ASKED = {
    "size": "split_or_run",
    "reread": "read_then_run",
    "outsider": "read_then_run",
    "no_repo": "edit_issue",
    "copy": "remove_or_run",
    "after_plan": "plan_or_run",
    "person": "do_step",
    "plan_problem": "edit_issue",
    # Only while no need for the GitHub permission names it: then taking the workflow file out of its Paths.
    "access": "edit_issue",
}
# A goal that acts as a person's connection. One that acts as the GitHub App has no connection to reconnect.
BY_CONNECTION = {**ACTIVE, "acts_as": "dave@example.com", "repos": ["o/r", "o/s"]}
PAGE = "https://github.com/settings/apps/muxxy/permissions"


def _held(kind: str, ref: str = "mh:i-1") -> dict:
    link = {"ref": ref, "state": "open", "task_id": None, "held_reason": REASONS[kind], "held_kind": kind}
    if kind in ("split", "by_plan"):
        link["split_into"] = ["mh:i-8", "mh:i-9"]
    return link


def test_each_kind_of_hold_maps_to_what_lifts_it_and_a_new_kind_with_none_fails():
    assert set(actions.LIFTS) == set(failures.HOLDS), "a hold with no action that lifts it, or one no sweep records"
    assert set(said.HELD) == set(failures.HOLDS), "a hold with no sentence"
    for kind, lift in actions.LIFTS.items():
        assert lift in actions.LIFT_BUTTONS, (kind, lift)
        assert lift == "" or lift in actions.STATE_ACTIONS or lift == "grant_github", (kind, lift)
        assert lift == "" or lift in actions.ASKS, f"{kind}: its need has no ask"
    assert set(REASONS) == set(failures.HOLDS), "a hold with no sample reason here"


def test_a_new_kind_of_hold_with_no_action_fails(monkeypatch):
    monkeypatch.setattr(failures, "HOLDS", (*failures.HOLDS, "new_kind"))
    with pytest.raises(AssertionError):
        test_each_kind_of_hold_maps_to_what_lifts_it_and_a_new_kind_with_none_fails()


@pytest.mark.parametrize("kind", sorted(failures.HOLDS))
def test_each_hold_asks_only_for_what_lifts_it(kind):
    found = actions.for_goal(BY_CONNECTION, [_held(kind)], [])
    if kind in ASKED:
        assert [(n["action"], n["ref"]) for n in found] == [(ASKED[kind], "mh:i-1")]
        assert found[0]["asks"] == actions.ASKS[ASKED[kind]]
    else:
        assert found == [], f"{kind}: no answer of a person's lifts it, so it asks nothing"


def test_an_issue_held_for_the_workflow_permission_offers_no_split_and_no_run_anyway():
    links = [_held("access", "mh:i-1"), _held("access", "mh:i-2")]
    found = actions.for_goal(BY_CONNECTION, links, [], missing=["workflow"])

    # One need for the permission, naming both issues (for_scopes), and nothing of their own.
    assert [(n["action"], n["issues"]) for n in found] == [("grant_github", ["mh:i-1", "mh:i-2"])]
    assert not any(n["action"] in ("split_or_run", "read_then_run", "plan_or_run") for n in found)
    # Refused for a reason the connection's scopes do not explain: each issue is asked to drop the workflow file
    # from its Paths, still with no Split and no Run anyway.
    alone = actions.for_goal(BY_CONNECTION, links, [], missing=[])
    assert [n["action"] for n in alone] == ["edit_issue", "edit_issue"]
    view = actions.held_view(links[0])
    assert view["lifted_by"] == "grant_github"
    assert view["held_buttons"] == [], "the card draws no Split and no Run anyway"
    # A need a model named about it is dropped too, whatever it asked for.
    asked = actions.actionable([{"what": "", "ref": "mh:i-1", "action": "open_issue"}], ACTIVE, links, [])
    assert asked == []


@pytest.mark.parametrize("kind", sorted(failures.HOLDS))
def test_no_button_offers_what_the_hold_refuses(kind):
    buttons = actions.held_view(_held(kind))["held_buttons"]
    assert len(buttons) == len(set(buttons)), "each button once"
    if kind != "size":
        assert "split" not in buttons, f"{kind}: splitting does not lift it"
    if kind in ("access", "outside", "gaps", "no_repo", "split", "by_plan"):
        assert "run_anyway" not in buttons, f"{kind}: Run anyway does not lift it"


@pytest.mark.parametrize("kind", sorted(failures.HOLDS))
def test_a_card_says_the_hold_in_one_served_sentence_with_the_reason_under_details(kind):
    shown = actions.held_view(_held(kind))["held_said"]

    assert shown["raw"] == REASONS[kind], "the reason as recorded, for Details"
    assert shown["kind"] == f"held_{kind}"
    for text in [shown["text"], *shown["wordings"].values()]:
        assert said.breaks(text) == [], (kind, text)
        assert "@" not in text and ".github" not in text, (kind, text)
        assert len(said.sentences(text)) <= 2, (kind, text)


def test_an_issue_nothing_holds_has_no_hold_view():
    assert actions.held_view({"ref": "mh:i-1", "state": "open", "held_reason": None}) == {
        "held_kind": None,
        "lifted_by": None,
        "held_buttons": [],
        "held_said": None,
        "run_label": None,
        "held_fix": None,
    }


def test_a_workflow_hold_on_a_goal_that_acts_as_the_app_offers_the_apps_permission_page():
    links = [_held("access", "mh:i-1"), _held("access", "mh:i-2")]
    found = actions.for_goal(ACTIVE, links, [], app_page=PAGE)

    assert [(n["action"], n["issues"], n["link"]) for n in found] == [("grant_github", ["mh:i-1", "mh:i-2"], PAGE)]
    assert "GitHub App" in found[0]["what"]
    assert not any(n["action"] in ("edit_issue", "open_issue") for n in found)


def test_the_app_need_falls_back_to_the_page_that_lists_the_apps():
    [need] = actions.for_goal(ACTIVE, [_held("access")], [], app_page="")
    assert need["link"] == "https://github.com/settings/apps"


@pytest.mark.parametrize("kind", ["no_repo", "size", "outsider", "access"])
def test_an_issue_muxxy_filed_for_itself_offers_neither_edit_nor_open(kind):
    link = {**_held(kind), "self_filed": True}
    found = actions.for_goal(BY_CONNECTION, [link], [])

    assert not any(n["action"] in ("edit_issue", "open_issue") for n in found)
    assert "open_issue" not in actions.held_view(link)["held_buttons"]
    asked = actions.actionable([{"what": "", "ref": "mh:i-1", "action": "open_issue"}], ACTIVE, [link], [])
    assert not any(n["action"] in ("edit_issue", "open_issue") for n in asked)


LOOKED = "2026-12-24T10:00:00+00:00"
MUXXYS = {"owner": "supervisor", "situation": "retry_due", "checked_at": LOOKED}
YOURS = {"owner": "operator", "situation": "failed", "checked_at": LOOKED}
OVER = {"owner": "planner", "situation": "canceled", "checked_at": LOOKED}
EDITED = {**_held("reread"), "task_id": "t-1", "title": "Fix the login page"}


def _stopped(status: str, standing: dict | None, **fields: str) -> dict:
    return {"id": "t-1", "status": status, "standing": standing, "reason_kind": "max_turns", **fields}


@pytest.mark.parametrize(
    ("task", "asked"),
    [
        (_stopped("blocked", MUXXYS), ["read_then_run"]),
        (_stopped("failed", MUXXYS), ["read_then_run"]),
        (_stopped("review_unresolved", MUXXYS), ["read_then_run"]),
        # Its goal ended and came back, so nobody answered for the issue.
        (_stopped("canceled", OVER, goal_ended="canceled"), ["read_then_run"]),
        # Whoever canceled it answered for the issue.
        (_stopped("canceled", OVER, goal_ended=""), []),
        # Something else asks about it already.
        (_stopped("failed", YOURS), ["open_task"]),
        # The Task Manager has yet to look at it, and may ask about it.
        (_stopped("failed", None, status_changed_at=LOOKED), ["open_task"]),
        (_stopped("blocked", None), []),
        (_stopped("blocked", MUXXYS, status_changed_at="2026-12-24T10:00:01+00:00"), []),
        (_stopped("queued", MUXXYS), []),
        (_stopped("running", MUXXYS), []),
    ],
)
def test_an_outsiders_edit_asks_to_be_read_while_its_task_is_stopped_or_blocked_and_nothing_else_asks(task, asked):
    found = actions.for_goal(ACTIVE, [EDITED], [task])
    assert [(need["action"], need["ref"]) for need in found] == [(action, "mh:i-1") for action in asked]


def test_the_need_of_an_outsiders_edit_says_the_task_kept_its_text_and_opens_the_issue():
    [need] = actions.for_goal(ACTIVE, [EDITED], [_stopped("blocked", MUXXYS)])
    assert need["what"] == (
        "Fix the login page keeps the text it had. Someone without write access changed this issue after it was read. "
        "Read it again, then press Run as written."
    )
    # Its buttons are on the issue's card, so it links there and not to the task's page.
    assert (need["asks"], need["title"], need["task_id"]) == ("Read the issue, then run it", "Fix the login page", "")


@pytest.mark.parametrize(
    ("goal", "link"),
    [
        ({**ACTIVE, "autonomy": "full"}, EDITED),
        ({**ACTIVE, "autonomy": "yolo"}, EDITED),
        (ACTIVE, {**EDITED, "state": "closed"}),
        (ACTIVE, {**EDITED, "split_into": ["mh:i-8", "mh:i-9"]}),
        (ACTIVE, {**EDITED, "held_reason": REASONS["copy"], "held_kind": "copy"}),
        (ACTIVE, {**EDITED, "held_reason": None, "held_kind": None}),
    ],
)
def test_no_edit_is_asked_about_that_nobody_can_let_run_or_whose_goal_asks_nobody(goal, link):
    assert actions.for_goal(goal, [link], [_stopped("blocked", MUXXYS)]) == []
