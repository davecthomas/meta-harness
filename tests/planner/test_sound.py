"""The sound part of a plan whose problems the planner could not settle (planner/sound.py)."""

import pytest

from meta_harness.planner import plans, sound

REPO = "o/r"


def _draft(name: str, *depends: str) -> dict:
    body = "Do it.\n\n## Acceptance checks\n\n- `pytest`"
    return plans.clean({"draft_id": name, "repo": REPO, "title": f"Title {name}", "body": body, "depends_on": depends})


def _item(ref: str, decision: str = plans.KEEP, depends: tuple = (), replaced: tuple = ()) -> dict:
    return plans.clean_item({"ref": ref, "decision": decision, "depends_on": depends, "replaced_by": replaced})


def _plan(drafts: list, items: tuple = ()) -> dict:
    return {"drafts": drafts, "items": list(items), "issues": [{"ref": i["ref"], "title": i["ref"]} for i in items]}


def _names(found: sound.Sound) -> tuple[list[str], list[str]]:
    return [d["draft_id"] for d in found.drafts], sorted(each["name"] for each in found.left_out)


def test_what_a_problem_is_about_is_left_out_with_all_that_waits_on_it_and_the_rest_goes_on():
    plan = _plan([_draft("a"), _draft("b"), _draft("c", "b"), _draft("d", "c"), _draft("e", "a")])
    found = sound.part(plan, [REPO], [(["b"], "it deletes the data")])
    assert _names(found) == (["a", "e"], ["b", "c", "d"])
    why = {each["name"]: each["why"] for each in found.left_out}
    assert why["b"] == "it deletes the data" and why["c"] == "it waits on Title b, which was left out"
    assert plans.validate(found.drafts, [REPO], found.items, plan["issues"]) == []


def test_a_split_issue_is_left_out_whole_and_so_is_an_issue_that_waits_on_what_is_left_out():
    split = _item("github:o/r#1", plans.SPLIT, replaced=("b", "c"))
    plan = _plan([_draft("a"), _draft("b"), _draft("c")], (split, _item("github:o/r#2", depends=("c",))))
    found = sound.part(plan, [REPO], [(["b"], "wrong")])
    assert _names(found) == (["a"], ["b", "c", "github:o/r#1", "github:o/r#2"]), "no issue is half done"
    assert {i["decision"] for i in found.items} == {plans.LEAVE_OUT}


def test_a_problem_about_an_issue_leaves_that_issue_out():
    plan = _plan([_draft("a")], (_item("github:o/r#1"), _item("github:o/r#2")))
    found = sound.part(plan, [REPO], [(["github:o/r#1"], "it is done already")])
    assert [i["decision"] for i in found.items] == [plans.LEAVE_OUT, plans.KEEP]


@pytest.mark.parametrize(
    ("drafts", "problems"),
    [
        ([_draft("a"), _draft("b")], [([], "the plan solves the wrong problem")]),
        ([_draft("a"), _draft("b")], [(["b"], "wrong"), ([], "the whole order is wrong")]),
        ([_draft("a"), _draft("b")], [(["no-such-task"], "wrong")]),
        ([_draft("a"), _draft("b", "a")], [(["a"], "wrong")]),
        ([_draft("a")], []),
    ],
    ids=["the whole plan", "one part and the whole", "an unknown name", "all of it waits on it", "no problem"],
)
def test_no_part_is_taken_for_sound_when_it_cannot_be_told_or_none_is_left(drafts, problems):
    assert sound.part(_plan(drafts), [REPO], problems) is None


def test_an_intakes_issue_with_a_problem_is_taken_out_of_the_plan_with_what_waits_on_it():
    plan = _plan(
        [_draft("a"), _draft("b", "github:o/r#1")],
        (_item("github:o/r#1", depends=("nowhere",)), _item("github:o/r#2"), _item("github:o/r#3", depends=("b",))),
    )
    found = sound.part(plan, [REPO], [(["github:o/r#1"], "it waits on something that isn't in the plan")], hold=True)

    assert _names(found) == (["a"], ["b", "github:o/r#1", "github:o/r#3"])
    assert [i["ref"] for i in found.items] == [i["ref"] for i in found.issues] == ["github:o/r#2"]
    why = {each["name"]: each["why"] for each in found.left_out}
    assert why["b"] == "it waits on github:o/r#1, which is on hold"
    assert why["github:o/r#3"] == "it waits on Title b, which was left out"


def test_an_intakes_plan_may_go_on_with_no_issue_and_one_with_nothing_left_has_no_sound_part():
    plan = _plan([_draft("a")], (_item("github:o/r#1"),))
    found = sound.part(plan, [REPO], [(["github:o/r#1"], "wrong")], hold=True)
    assert _names(found) == (["a"], ["github:o/r#1"]) and found.issues == []

    alone = _plan([], (_item("github:o/r#1"),))
    assert sound.part(alone, [REPO], [(["github:o/r#1"], "wrong")], hold=True) is None
