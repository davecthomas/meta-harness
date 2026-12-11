"""The Repos page's Activity tab: the repos by latest contribution, and each one's own pull requests."""

from datetime import datetime, timedelta, timezone

import pytest

from meta_harness.planner import activity

NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


def at(hours_ago: float) -> str:
    return (NOW - timedelta(hours=hours_ago)).isoformat()


class Reader:
    """The event service, holding the events given in position order."""

    def __init__(self, *events: tuple[str, str, float, dict]) -> None:
        self.events = [
            {"position": n, "task_id": task_id, "event_type": kind, "time_utc": at(hours), "payload": payload}
            for n, (task_id, kind, hours, payload) in enumerate(events, start=1)
        ]

    def read(
        self, from_position: int = 0, limit: int = 500, before_position: int | None = None, **filters: str
    ) -> dict:
        found = [
            e
            for e in self.events
            if e["position"] > from_position and all(e[k] in v.split(",") for k, v in filters.items())
        ][:limit]
        return {"events": found, "next_position": found[-1]["position"] if found else from_position}


def task(task_id: str, repo: str, hours_ago: float, **fields: object) -> dict:
    return {
        "id": task_id,
        "repo": repo,
        "title": task_id,
        "status": "ready",
        "pr_url": f"https://github.com/{repo}/pull/1",
        "created_at": at(hours_ago),
        "updated_at": at(hours_ago),
        **fields,
    }


def order(tasks: list[dict], reader: Reader) -> list[str]:
    return [r["repo"] for r in activity.activity(tasks, reader, 91, NOW)["repos"]]


@pytest.mark.parametrize(
    ("kind", "payload"),
    [
        ("pull_request_opened", {}),
        ("pull_request_summary", {"fix_round": 1}),
        ("pull_request_merged", {}),
        ("pull_request_closed", {}),
    ],
)
def test_the_repo_whose_pull_request_was_last_opened_fixed_merged_or_closed_is_first(kind: str, payload: dict) -> None:
    tasks = [task("t-old", "o/old", 50), task("t-new", "o/new", 10)]
    assert order(tasks, Reader()) == ["o/new", "o/old"], "with no event, by when each task was created"
    found = activity.activity(tasks, Reader(("t-old", kind, 2, payload)), 91, NOW)
    assert [(r["repo"], r["contributed_at"]) for r in found["repos"]] == [("o/old", at(2)), ("o/new", at(10))]


@pytest.mark.parametrize(
    ("kind", "payload"), [("attempt_finished", {"tier": "review"}), ("pull_request_summary", {"fix_round": 0})]
)
def test_a_run_the_opening_summary_or_an_edit_of_the_task_is_no_contribution(kind: str, payload: dict) -> None:
    tasks = [task("t-old", "o/old", 50, updated_at=at(1)), task("t-new", "o/new", 10)]
    assert order(tasks, Reader(("t-old", kind, 2, payload))) == ["o/new", "o/old"]


def test_times_are_compared_as_times_and_a_tie_goes_by_name_in_whatever_order_the_tasks_come() -> None:
    # 13:30 at +02:00 is 11:30 UTC: after 12:00 UTC as text, and before it as a time.
    early = task("t-e", "o/early", 1, created_at="2026-11-30T13:30:00+02:00")
    tied = [task("t-b", "o/Beta", 0), task("t-a", "o/alpha", 0, created_at="2026-11-30T12:00:00Z")]
    assert order([early, *tied], Reader()) == ["o/alpha", "o/Beta", "o/early"]
    assert order([*reversed(tied), early], Reader()) == ["o/alpha", "o/Beta", "o/early"]


def test_a_busy_repo_never_hides_a_quiet_one_and_each_says_how_many_it_leaves_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(activity, "REPO_LIMIT", 2)
    tasks = [task("t-quiet", "o/quiet", 100), *[task(f"t-{n}", "o/busy", 10 - n) for n in range(4)]]
    # A pull request the limit leaves out still counts toward when its repo was last contributed to.
    found = activity.activity(tasks, Reader(("t-0", "pull_request_merged", 1, {})), 91, NOW)
    assert found["repos"] == [
        {"repo": "o/busy", "contributed_at": at(1), "total": 4, "left_out": 2},
        {"repo": "o/quiet", "contributed_at": at(100), "total": 1, "left_out": 0},
    ]
    assert [p["task_id"] for p in found["prs"]] == ["t-quiet", "t-2", "t-3"], "each repo's newest, oldest first"
    assert (found["total"], found["left_out"]) == (5, 2)


def test_a_repo_named_in_two_cases_is_one_repo_with_its_newest_spelling() -> None:
    found = activity.activity([task("t-1", "Acme/API", 5), task("t-2", "acme/api", 2)], Reader(), 91, NOW)
    assert [(r["repo"], r["total"]) for r in found["repos"]] == [("acme/api", 2)]
    assert {p["repo"] for p in found["prs"]} == {"acme/api"}


def test_with_no_pull_request_there_is_no_repo() -> None:
    found = activity.activity([task("t-1", "o/r", 5, pr_url=None)], Reader(), 91, NOW)
    assert found == {"days": 91, "total": 0, "left_out": 0, "repos": [], "prs": []}


def test_a_reopened_tasks_pull_request_is_shown_by_its_own_opening_and_end_not_the_earlier_ones() -> None:
    """Its issue opened again after its first pull request merged, and its new work opened a second one."""
    first, second = "https://github.com/o/r/pull/1", "https://github.com/o/r/pull/2"
    reopened = task("t-r", "o/r", 10, pr_url=second)
    reader = Reader(
        ("t-r", "pull_request_opened", 9, {"pr_url": first}),
        ("t-r", "pull_request_merged", 8, {"pr_url": first}),
        ("t-r", "pull_request_opened", 3, {"pr_url": second}),
    )

    [shown] = activity.activity([reopened], reader, 91, NOW)["prs"]

    assert (shown["state"], shown["opened_at"], shown["state_at"]) == ("waiting", at(3), at(10))
