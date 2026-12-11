"""A split's parts run in the order drafted (splits.order): each part waits for the earlier parts the split model
names, and for every earlier part whose paths overlap its own, unless the model says it stands alone. A draft names
them as "part N"; once each earlier part is an issue, the part's Depends on: line names that issue in the form its
tracker reads (split_issue.py). Filing and the sweep's hold are in test_sizing.py."""

from meta_harness.planner import splits
from meta_harness.trackers import github, jira

REPO = "davecthomas/meta-harness"


def _part(needs: tuple[int, ...] = (), alone: bool = False) -> dict:
    return {"needs": list(needs), "stands_alone": alone}


def test_a_part_waits_for_each_earlier_part_whose_paths_overlap_its_own():
    paths = [
        ["console/src/features/goals"],
        ["console/src/features/goals/GoalPage.tsx"],
        ["src/meta_harness/planner"],
        ["./console/src/features/goals/"],
    ]

    # A directory overlaps every file under it, as admission's locks have it.
    assert splits.order([_part()] * 4, paths) == [[], [0], [], [0, 1]]


def test_a_part_waits_for_the_earlier_parts_the_model_names_and_never_a_later_one():
    parts = [_part(needs=(2,)), _part(needs=(1, 1)), _part(needs=(2, 3, 9, 0))]

    assert splits.order(parts, [["a"], ["b"], ["c"]]) == [[], [0], [1]]


def test_a_part_that_stands_alone_waits_for_nothing_even_where_it_shares_paths():
    assert splits.order([_part(), _part(needs=(1,), alone=True)], [["src"], ["src/x.py"]]) == [[], []]


def test_a_draft_names_the_earlier_parts_it_waits_for_as_part_numbers():
    waits = splits.compose("Do it.", "It works.", ["src"], ["make test"], "jira:VL-1", [0, 2])
    alone = splits.compose("Do it.", "It works.", ["src"], ["make test"], "jira:VL-1", [])

    assert "\nDepends on: part 1, part 3\n" in waits
    assert "Depends on" not in alone and "Split from VL-1" in alone


def test_a_part_names_the_issues_its_earlier_parts_became_in_the_form_its_tracker_reads():
    body = splits.compose("Do it.", "It works.", ["src"], ["make test"], "jira:VL-1", [0, 1])
    own, named = splits.take_depends(body + "\nDepends on: VL-9, part 3\n")

    assert "Depends on" not in own and named == ["part 1", "part 2", "VL-9", "part 3"]
    # Part 3 is this part or a later one: it has no issue yet, so it is left off. A name a person wrote stays.
    names = splits.depends_names(named, ["jira:VL-11", "jira:VL-12"])
    assert names == ["VL-11", "VL-12", "VL-9"]
    text = splits.with_depends(own, names)
    assert jira.depends_on({"key": "VL-13", "fields": {}}, text) == ["jira:VL-11", "jira:VL-12", "jira:VL-9"]

    on_github = splits.with_depends(own, splits.depends_names(["part 1"], [f"github:{REPO}#40"]))
    assert github.depends_on(REPO, on_github) == [f"github:{REPO}#40"]


def test_a_part_with_no_earlier_part_to_name_gets_no_depends_on_line():
    body = splits.compose("Do it.", "It works.", ["src"], ["make test"], "jira:VL-1", [0])
    own, named = splits.take_depends(body)

    # The first part has no earlier part, so "part 1" names nothing yet.
    assert splits.with_depends(own, splits.depends_names(named, [])) == own
    assert splits.take_depends(own) == (own, [])
    assert own == splits.compose("Do it.", "It works.", ["src"], ["make test"], "jira:VL-1"), "spacing kept"
