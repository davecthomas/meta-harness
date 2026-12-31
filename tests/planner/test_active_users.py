"""The Overview's last 24 hours, including work that never made the daily cost buckets."""

from datetime import timedelta

import pytest

from meta_harness.planner import active_users

from .test_user_activity import ANA, BO, CY, NOW, STRANGER, events, goal, task

pytestmark = pytest.mark.console_source

SINCE = NOW - timedelta(days=1)
OLD = SINCE - timedelta(seconds=1)
PULL = "https://github.com/acme/api/pull/12"
OTHER = "https://github.com/acme/web/pull/12"


def test_the_cutoff_moves_without_a_new_event_and_totals_cover_only_active_people() -> None:
    people = {ANA: 2, BO: 3, CY: 4, "system": 8}
    goals = [
        goal("g-a", ANA, OLD.isoformat()),
        goal("g-b", BO, SINCE.isoformat()),
        goal("g-c", CY, OLD.isoformat()),
        goal("g-s", "system", NOW.isoformat()),
        goal("g-x", STRANGER, NOW.isoformat()),
    ]
    tasks = [task("t-a", ANA, NOW.isoformat())]
    found = active_users.accounts(SINCE, NOW, people, goals, tasks, [], [])
    assert active_users.answer(SINCE, found) == {
        "since": SINCE.isoformat(),
        "count": 2,
        "users": [
            {"user": ANA, "last_at": NOW.isoformat(), "open_goals": 2, "open_prs": 0, "created_prs": 0},
            {"user": BO, "last_at": SINCE.isoformat(), "open_goals": 3, "open_prs": 0, "created_prs": 0},
        ],
        "totals": {"open_goals": 5, "open_prs": 0, "created_prs": 0},
    }
    later = timedelta(microseconds=1)
    assert list(active_users.accounts(SINCE + later, NOW + later, people, goals, tasks, [], [])) == [ANA]


@pytest.mark.parametrize(
    ("kind", "payload", "counts"),
    [
        ("document_review_finished", {"goal_id": "g", "state": "partial"}, True),
        ("document_review_finished", {"goal_id": "g", "state": "failed"}, False),
        ("document_review_finished", {"goal_id": "g", "state": "canceled"}, False),
        ("goal_met", {"goal_id": "g"}, True),
        ("pull_request_merged", {"pr_url": PULL}, True),
        ("pull_request_merged", {"pr_url": PULL, "merged_at": OLD.isoformat()}, False),
        ("pull_request_opened", {"pr_url": PULL}, False),
        ("pull_request_created", {"pr_url": PULL, "created_at": OLD.isoformat()}, False),
        ("attempt_finished", {"spent_usd": "0.00001"}, True),
        ("attempt_finished", {"spent_usd": "0"}, False),
        ("task_routed", {"classifier_usd": "0.1"}, True),
        ("task_routed", {}, False),
    ],
)
def test_work_on_an_old_task_or_goal(kind: str, payload: dict, counts: bool) -> None:
    tasks = [task("t", ANA, OLD.isoformat())]
    goals = [goal("g", ANA, None)]
    event = events(("t", kind, NOW.isoformat(), payload)).events
    found = active_users.accounts(SINCE, NOW, {ANA: 0}, goals, tasks, event, [])
    assert bool(found) is counts


def test_paid_calls_belong_to_the_goal_then_the_task_and_only_then_the_payer() -> None:
    calls = [("g", None, CY, SINCE), (None, "t", CY, NOW), (None, None, CY.upper(), OLD)]
    tasks = [task("t", BO, OLD.isoformat())]
    found = active_users.accounts(SINCE, NOW, {ANA: 0, BO: 0, CY: 0}, [goal("g", ANA, None)], tasks, [], calls)
    assert {who: row.last for who, row in found.items()} == {ANA: SINCE, BO: NOW}


def held(task_id: str, url: str | None, who: str = ANA) -> dict:
    return {**task(task_id, who, OLD.isoformat()), "pr_url": url, "status": "canceled", "updated_at": NOW}


def test_a_retry_and_a_second_task_count_one_pr_and_only_its_own_end_closes_it() -> None:
    first = {"pr_url": OTHER, "created_at": SINCE.isoformat()}
    second = {"pr_url": PULL, "created_at": (NOW - timedelta(hours=1)).isoformat()}
    recorded = NOW.isoformat()
    history = events(
        ("t", "pull_request_created", recorded, first),
        ("t", "pull_request_closed", recorded, {"pr_url": OTHER}),
        ("t", "pull_request_created", recorded, second),
        ("t", "pull_request_created", recorded, second),
    ).events
    tasks = [held("t", PULL), held("copy", PULL.upper()), {**held("old", f"{PULL}3"), "updated_at": OLD}]
    found = active_users.accounts(SINCE, NOW, {ANA: 1}, [], tasks, history, [])
    active_users.count_pulls(found, tasks, {"t": history}, SINCE)
    summary = active_users.answer(SINCE, found)
    assert summary["users"][0]["last_at"] == second["created_at"]
    assert summary["totals"] == {"open_goals": 1, "open_prs": 2, "created_prs": 2}


@pytest.mark.parametrize(
    ("current", "kind", "payload"),
    [
        (PULL, "pull_request_opened", {"pr_url": PULL}),
        (None, "pull_request_opened", {"pr_url": PULL}),
        (PULL, "pull_request_created", {"pr_url": PULL, "created_at": "missing"}),
        (PULL, "pull_request_merged", {"pr_url": PULL}),
    ],
)
def test_an_unverified_pr_never_hides_other_creations_or_counts_twice(
    current: str | None, kind: str, payload: dict
) -> None:
    history = events(("t", kind, NOW.isoformat(), payload)).events
    people = {ANA: active_users.Account(NOW, 1, created={OTHER}), BO: active_users.Account(SINCE, 2)}
    active_users.count_pulls(people, [held("t", current), held("copy", PULL.upper())], {"t": history}, SINCE)
    summary = active_users.answer(SINCE, people)
    assert summary["users"][0]["created_prs"] == 1
    assert summary["users"][0]["unverified_created"] == 1
    assert summary["users"][1]["created_prs"] == 0
    assert "unverified_created" not in summary["users"][1]
    assert summary["totals"]["created_prs"] == 1
    assert summary["totals"]["unverified_created"] == 1


def test_a_task_url_alone_cannot_prove_creation_and_a_bad_url_cannot_prove_state() -> None:
    people = {ANA: active_users.Account(NOW, 1), BO: active_users.Account(SINCE, 2)}
    active_users.count_pulls(people, [held("t", PULL), held("other", "unknown", BO)], {}, SINCE)
    summary = active_users.answer(SINCE, people)
    assert summary["users"][0]["unverified_created"] == 1
    assert summary["users"][0]["open_prs"] == 1
    assert summary["users"][1]["unverified_open"] == 1
    assert summary["totals"] == {
        "open_goals": 3,
        "open_prs": 1,
        "unverified_open": 1,
        "created_prs": 0,
        "unverified_created": 2,
    }


def test_a_prior_opening_proves_age_and_an_adopted_pr_is_not_a_creation() -> None:
    history = events(
        ("t", "pull_request_opened", OLD.isoformat(), {"pr_url": PULL}),
        ("t", "pull_request_opened", NOW.isoformat(), {"pr_url": PULL}),
    ).events
    tasks = [held("t", PULL), {**held("other", OTHER), "goal_type": "pull_request"}]
    people = {ANA: active_users.Account(NOW, 1)}
    active_users.count_pulls(people, tasks, {"t": history}, SINCE)
    assert active_users.answer(SINCE, people)["totals"] == {"open_goals": 1, "open_prs": 2, "created_prs": 0}


def test_a_merge_or_a_stored_end_closes_only_that_pr_even_on_canceled_tasks() -> None:
    history = events(
        ("t", "pull_request_created", NOW.isoformat(), {"pr_url": PULL, "created_at": OLD.isoformat()}),
        ("t", "pull_request_merged", NOW.isoformat(), {"pr_url": PULL.upper()}),
    ).events
    tasks = [held("t", PULL), {**held("other", OTHER), "outcome": "closed", "updated_at": OLD}]
    people = active_users.accounts(SINCE, NOW, {ANA: 1}, [], tasks, history, [])
    active_users.count_pulls(people, tasks, {"t": history}, SINCE)
    assert active_users.answer(SINCE, people)["totals"] == {"open_goals": 1, "open_prs": 0, "created_prs": 0}
