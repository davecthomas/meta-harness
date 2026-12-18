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
            {
                "position": n,
                "task_id": task_id,
                "event_type": kind,
                "time_utc": at(hours),
                "payload": payload,
                "goal_id": payload.get("goal_id"),
            }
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
    assert [(r["repo"], r["contributed_at"], r["total"], r["left_out"]) for r in found["repos"]] == [
        ("o/busy", at(1), 4, 2),
        ("o/quiet", at(100), 1, 0),
    ]
    assert found["repos"][0]["states"]["waiting"] == 4, "the states cover the pull requests the limit leaves out"
    assert [p["task_id"] for p in found["prs"]] == ["t-quiet", "t-2", "t-3"], "each repo's newest, oldest first"
    assert (found["total"], found["left_out"]) == (5, 2)


def test_a_repo_named_in_two_cases_is_one_repo_with_its_newest_spelling() -> None:
    found = activity.activity([task("t-1", "Acme/API", 5), task("t-2", "acme/api", 2)], Reader(), 91, NOW)
    assert [(r["repo"], r["total"]) for r in found["repos"]] == [("acme/api", 2)]
    assert {p["repo"] for p in found["prs"]} == {"acme/api"}


def test_with_no_pull_request_there_is_no_repo() -> None:
    found = activity.activity([task("t-1", "o/r", 5, pr_url=None)], Reader(), 91, NOW)
    assert found == {"days": 91, "year": None, "first_year": 2026, "total": 0, "left_out": 0, "repos": [], "prs": []}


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


CHICAGO = "America/Chicago"


def day_of(found: dict, repo: str = "o/r") -> dict[str, dict]:
    [shown] = [r for r in found["repos"] if r["repo"] == repo]
    return {d["date"]: d for d in shown["days"]}


def test_days_are_dated_in_the_viewers_zone() -> None:
    # NOW is 2026-11-30 12:00 UTC. 23:00 UTC on the 29th is 17:00 in Chicago, 00:30 UTC on the 30th is 18:30 on the 29th.
    reader = Reader(
        ("t-1", "pull_request_opened", 12.5 - 0.5 + 0.0, {}),
        ("t-1", "pull_request_merged", 11.5, {}),
    )
    found = activity.activity([task("t-1", "o/r", 20)], reader, 91, NOW, CHICAGO)
    assert set(day_of(found)) == {"2026-11-29"}, "00:00 UTC on the 30th is the evening of the 29th in Chicago"
    assert set(day_of(activity.activity([task("t-1", "o/r", 20)], reader, 91, NOW))) == {"2026-11-30"}


def test_each_kind_has_its_own_count_and_a_fix_that_changed_nothing_is_no_push() -> None:
    reader = Reader(
        ("t-1", "pull_request_opened", 30, {}),
        ("t-1", "pull_request_summary", 29, {"fix_round": 1}),
        ("t-1", "pull_request_summary", 28, {"fix_round": 2, "changed": False}),
        ("t-1", "pull_request_summary", 27, {"fix_round": 0}),
        ("t-1", "pull_request_reviewed", 5, {"round": 1}),
        ("t-1", "pull_request_reviewed", 4, {"round": 2}),
        ("t-1", "pull_request_merged", 3, {}),
        ("t-2", "pull_request_closed", 3, {}),
    )
    tasks = [task("t-1", "o/r", 40), task("t-2", "o/r", 40)]
    days = day_of(activity.activity(tasks, reader, 91, NOW))
    assert days["2026-11-29"] == {
        "date": "2026-11-29", "pushes": 2, "opened": 1, "merged": 0, "closed": 0, "reviews": 0, "goals_met": 0,
    }  # fmt: skip
    assert days["2026-11-30"] == {
        "date": "2026-11-30", "pushes": 0, "opened": 0, "merged": 1, "closed": 1, "reviews": 2, "goals_met": 0,
    }  # fmt: skip


def test_a_goal_met_counts_in_each_repo_where_the_goal_has_a_pull_request() -> None:
    reader = Reader(("", "goal_met", 2, {"goal_id": "g-1"}), ("", "goal_met", 2, {"goal_id": "g-other"}))
    tasks = [
        task("t-1", "o/a", 40, goal_id="g-1"),
        task("t-2", "o/b", 40, goal_id="g-1"),
        task("t-3", "o/c", 40, goal_id="g-3"),
    ]
    found = activity.activity(tasks, reader, 91, NOW)
    assert [day_of(found, r).get("2026-11-30", {}).get("goals_met") for r in ("o/a", "o/b", "o/c")] == [1, 1, None]


def test_states_count_every_pull_request_and_a_held_one_is_held(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(activity, "REPO_LIMIT", 2)
    tasks = [task(f"t-{n}", "o/r", 10 + n) for n in range(5)]
    tasks[0]["status"] = "closed"
    monkeypatch.setattr(activity, "held_by", lambda t: "github" if t["id"] == "t-1" else None)
    found = activity.activity(tasks, Reader(), 91, NOW)
    [shown] = found["repos"]
    assert len(found["prs"]) == 2
    assert shown["states"] == {
        "blocked": 0, "waiting": 3, "in_review": 0, "left_open": 0, "merged": 1, "closed": 0, "held": 1,
    }  # fmt: skip


def test_a_zone_that_names_none_is_refused() -> None:
    with pytest.raises(activity.UnknownZone, match="Reload the page"):
        activity.activity([], Reader(), 91, NOW, "Mars/Olympus")


def at_time(*events: tuple[str, str, str]) -> Reader:
    """A reader whose events carry the given times: (task, kind, time_utc)."""
    reader = Reader(*[(t, k, 0, {}) for t, k, _ in events])
    for event, (_, _, when) in zip(reader.events, events, strict=True):
        event["time_utc"] = when
    return reader


def test_a_pull_request_opened_in_december_and_merged_in_january_counts_in_both_years() -> None:
    pull = task("t-1", "o/r", 0, created_at="2025-12-31T10:00:00+00:00")
    reader = at_time(
        ("t-1", "pull_request_opened", "2025-12-31T10:00:00+00:00"),
        ("t-1", "pull_request_merged", "2026-01-02T10:00:00+00:00"),
    )
    for year, kind in ((2025, "opened"), (2026, "merged")):
        found = activity.activity([pull], reader, 91, NOW, year=year)
        assert (found["year"], found["total"], found["repos"][0]["states"]["waiting"]) == (year, 1, 1)
        assert sum(d[kind] for d in found["repos"][0]["days"]) == 1
        assert all(d["date"].startswith(str(year)) for d in found["repos"][0]["days"])


def test_an_event_just_after_new_year_in_utc_is_in_the_year_before_in_a_zone_behind_it() -> None:
    pull = task("t-1", "o/r", 0, created_at="2025-12-20T10:00:00+00:00")
    reader = at_time(("t-1", "pull_request_merged", "2026-01-01T03:00:00+00:00"))
    found = activity.activity([pull], reader, 91, NOW, tz=CHICAGO, year=2025)
    assert day_of(found)["2025-12-31"]["merged"] == 1
    assert activity.activity([pull], reader, 91, NOW, tz=CHICAGO, year=2026)["total"] == 0


def test_a_year_shows_only_pull_requests_with_a_contribution_in_it_and_first_year_is_the_oldest_task() -> None:
    old = task("t-old", "o/old", 0, created_at="2024-05-01T10:00:00+00:00")
    new = task("t-new", "o/new", 5)
    found = activity.activity([old, new], at_time(), 91, NOW, year=2026)
    assert [r["repo"] for r in found["repos"]] == ["o/new"]
    assert found["first_year"] == 2024
    assert activity.activity([old, new], at_time(), 91, NOW, year=2025)["repos"] == []


@pytest.mark.parametrize("year", [1999, 2027])
def test_a_year_before_2000_or_after_this_one_is_refused_by_name(year: int) -> None:
    with pytest.raises(activity.UnknownYear, match=str(year)):
        activity.activity([], Reader(), 91, NOW, year=year)
