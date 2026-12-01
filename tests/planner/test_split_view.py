"""What a goal's page is told of a split (splits.view): one place writes a split's reason and reads it back, and
the page asks for someone only where the operator's needs do."""

from typing import Any

import pytest

from meta_harness.planner import progress, splits

PARTS = ["github:o/r#11", "github:o/r#12"]


def _link(**fields: Any) -> dict[str, Any]:
    return {"ref": "github:o/r#1", "state": "open", "split_into": None, "held_reason": None, **fields}


def test_a_plans_split_gives_the_plans_reason_and_is_never_for_size():
    link = _link(split_into=PARTS, held_reason=splits.plan_reason(2, "It holds two changes"), size="large")
    assert link["held_reason"] == (
        "the plan split it into 2 smaller tasks, which run in its place: It holds two changes"
    )
    assert splits.view(link) == {
        "was_split": True,
        "replaced": True,
        "split_for_size": False,
        "split_why": "It holds two changes",
    }
    assert splits.plan_reason(1) == "the plan split it into 1 smaller task, which run in its place"
    assert splits.view(_link(split_into=PARTS, held_reason=splits.plan_reason(2)))["split_why"] is None


def test_a_large_issues_split_gives_what_made_it_large():
    link = _link(
        split_into=PARTS, held_reason=splits.reason(PARTS), size="large", sizing={"reasons": ["Two services."]}
    )
    found = splits.view(link)
    assert (found["split_for_size"], found["split_why"]) == (True, "Two services.")
    small = splits.view({**link, "size": "small"})
    assert (small["split_for_size"], small["split_why"]) == (False, None)


@pytest.mark.parametrize("split_into", [None, []])
def test_a_held_issue_and_a_split_under_way_are_not_split(split_into: list[str] | None):
    link = _link(split_into=split_into, held_reason="sized large: it spans two services", size="large")
    assert splits.view(link) == {
        "was_split": False,
        "replaced": False,
        "split_for_size": False,
        "split_why": None,
    }


def test_replaced_is_what_the_needs_skip():
    for fields in ({}, {"task_id": "t-1"}, {"run_anyway": True}, {"run_anyway": True, "task_id": "t-1"}):
        link = _link(split_into=PARTS, held_reason=splits.reason(PARTS), **fields)
        assert splits.view(link)["replaced"] == splits.is_replaced(link)
    # With no record of its parts, only a task of its own is asked about.
    old = _link(held_reason=splits.reason(PARTS))
    assert splits.view(old)["replaced"]
    assert not splits.view({**old, "task_id": "t-1"})["replaced"]


def test_the_issues_route_serves_it():
    link = _link(split_into=PARTS, held_reason=splits.reason(PARTS))
    assert splits.view(link).items() <= progress._sizing_view(link).items()
