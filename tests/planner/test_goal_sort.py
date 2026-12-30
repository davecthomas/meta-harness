# Created by Muxxy in run t-fc07a8a3f449:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""`GET /v1/goals` sorts the whole list by a column of the Goals page before it takes a page (planner/store.py
`GOAL_SORTS`, planner/service.py `worked_out_page`)."""

import pytest

from meta_harness import db, owners
from meta_harness.planner import store

from .test_goal_budget import _goal, _spend, world  # noqa: F401 - fixtures
from .test_planner import OPERATOR, migrated, registry  # noqa: F401 - fixtures

pytestmark = pytest.mark.db


def _set(goal_id: str, **columns) -> None:
    with db.session(autocommit=True) as conn:
        for column, value in columns.items():
            conn.execute(f"UPDATE planner.goal SET {column} = %s WHERE id = %s", (value, goal_id))


def _ids(client, mine: set[str], **params) -> list[str]:
    found = client.get("/v1/goals", params={"limit": 1000, **params}, headers=OPERATOR).json()["goals"]
    return [goal["id"] for goal in found if goal["id"] in mine]


@pytest.fixture
def no_goals(migrated) -> None:  # noqa: F811
    """No goal another test left: each list here is read whole, many times, so each one left costs every test."""
    with db.connect(autocommit=True) as conn:
        conn.execute("TRUNCATE planner.goal CASCADE")


@pytest.fixture
def goals(no_goals, world):  # noqa: F811
    """Four goals, created oldest first: d, c, b, a hold the names they sort by, and the last has nothing to sort by."""
    client, events, tracker, tasks = world
    made = [_goal(client, tracker, issues=1) for _ in range(4)]
    one, two, three, blank = made
    _set(one["id"], title="banana", status="met", modality="fix", label="m", repos=["z/z"], max_usd="10")
    _set(two["id"], title="Apple", status="active", modality="feature", label="a", repos=["b/b"], max_usd="20")
    _set(three["id"], title="cherry", status="canceled", modality="fix", label="z", repos=["a/a"], max_usd="10")
    _set(blank["id"], title="Date", status="paused", modality="feature", label=None, repos=[], max_usd=None)
    _spend(events, tasks, one, "5")
    _spend(events, tasks, two, "2")
    _spend(events, tasks, three, "1.5")
    return client, made


def _both_ways(client, mine: set[str], sort: str, first: list[str], last: list[str]) -> None:
    """The goals with a value come first, in order, and reversed when descending; the ones without come last."""
    assert _ids(client, mine, sort=sort) == [*first, *last], sort
    assert _ids(client, mine, sort=sort, descending="true") == [*reversed(first), *last], sort


def test_each_name_sorts_in_both_directions_with_a_blank_last(goals):
    client, made = goals
    one, two, three, blank = (goal["id"] for goal in made)
    mine = {one, two, three, blank}
    _both_ways(client, mine, "title", [two, one, three, blank], [])
    _both_ways(client, mine, "status", [two, blank, one, three], [])
    _both_ways(client, mine, "created", [one, two, three, blank], [])
    _both_ways(client, mine, "label", [two, one, three], [blank])
    _both_ways(client, mine, "repos", [three, two, one], [blank])
    # No runs is a cost of zero, not a blank. Used: two 2/20, three 1.5/10, one 5/10; blank has no budget.
    _both_ways(client, mine, "cost", [blank, three, two, one], [])
    _both_ways(client, mine, "budget", [two, three, one], [blank])
    # By name, feature before fix; goals that tie come newest first in both directions.
    assert _ids(client, mine, sort="source") == [blank, two, three, one]
    assert _ids(client, mine, sort="source", descending="true") == [three, one, blank, two]


def test_the_user_sorts_by_the_name_the_page_shows(goals):
    client, made = goals
    mine = {goal["id"] for goal in made}
    # In neither the order they were created nor its reverse. The other two are the sysadmin's.
    _set(made[0]["id"], owner="zoe@example.com")
    _set(made[2]["id"], owner="amy@example.com")
    found = client.get("/v1/goals", params={"limit": 1000, "sort": "user"}, headers=OPERATOR).json()["goals"]
    names = [goal["owner_name"] for goal in found]
    assert names == sorted(names) and len(set(names)) == 3
    assert _ids(client, mine, sort="user") == [goal["id"] for goal in found if goal["id"] in mine]


def test_a_cost_that_could_not_be_read_goes_last_both_ways(goals, monkeypatch):
    client, made = goals
    monkeypatch.setattr(client.app.state.goal_costs, "get", lambda: (None, "unreadable"))
    mine = {goal["id"] for goal in made}
    newest_first = _ids(client, mine)
    assert _ids(client, mine, sort="cost") == newest_first
    assert _ids(client, mine, sort="cost", descending="true") == newest_first


def test_two_pages_of_a_sorted_list_hold_each_goal_once(goals):
    client, made = goals
    # Goals that tie in every sort: only a fixed order among them keeps one off two pages.
    with db.session(autocommit=True) as conn:
        for _ in range(8):
            store.create(conn, "dave", store.NewGoal(statement="Work.", repos=["o/r"], label=None))
    for sort in store.GOAL_SORT_NAMES:
        for descending in ("false", "true"):
            seen: list[str] = []
            for offset in range(0, 1000, 3):
                page = client.get(
                    "/v1/goals",
                    params={"limit": 3, "offset": offset, "sort": sort, "descending": descending},
                    headers=OPERATOR,
                ).json()
                seen += [goal["id"] for goal in page["goals"]]
                if offset + 3 >= page["total"]:
                    break
            assert len(seen) == len(set(seen)) == page["total"], (sort, descending)
            assert {goal["id"] for goal in made} <= set(seen)


def test_filters_only_mine_and_total_answer_the_same_with_a_sort(goals):
    client, _ = goals
    for params in ({"status": "active,met"}, {"mine": "true"}, {"status": "paused", "mine": "true"}):
        plain = client.get("/v1/goals", params={"limit": 1000, **params}, headers=OPERATOR).json()
        for sort in store.GOAL_SORT_NAMES:
            sorted_ = client.get("/v1/goals", params={"limit": 1000, "sort": sort, **params}, headers=OPERATOR).json()
            assert sorted_["total"] == plain["total"], (sort, params)
            assert {g["id"] for g in sorted_["goals"]} == {g["id"] for g in plain["goals"]}, (sort, params)


def test_a_goal_whose_spend_is_hidden_is_last_by_cost_and_by_budget(goals, monkeypatch):
    client, made = goals
    one, two, three, blank = (goal["id"] for goal in made)
    original = owners._access

    def access(goal, on_team=None):
        found = original(goal, on_team)
        return found._replace(spend=False) if goal["id"] == two else found

    monkeypatch.setattr(owners, "_access", access)
    mine = {one, two, three, blank}
    _both_ways(client, mine, "cost", [blank, three, one], [two])
    _both_ways(client, mine, "budget", [three, one], [blank, two])


def test_with_no_sort_the_list_is_newest_first(goals):
    client, made = goals
    mine = {goal["id"] for goal in made}
    assert _ids(client, mine) == [goal["id"] for goal in reversed(made)]


def test_a_name_not_in_the_table_is_a_bad_query_value(goals):
    client, _ = goals
    assert client.get("/v1/goals", params={"sort": "color"}, headers=OPERATOR).status_code == 422
