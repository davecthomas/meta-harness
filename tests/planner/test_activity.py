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


def counted(tasks: list[dict], reader: Reader, *args: object, **kwargs: object) -> dict:
    """The activity counted from what is read of these tasks."""
    return activity.activity(activity.facts(tasks, reader), *args, **kwargs)  # type: ignore[arg-type]


def merged_of(tasks: list[dict], reader: Reader, *args: object, **kwargs: object) -> dict:
    """The merged pull requests counted from what is read of these tasks."""
    return activity.merged(activity.facts(tasks, reader), *args, **kwargs)  # type: ignore[arg-type]


def order(tasks: list[dict], reader: Reader) -> list[str]:
    return [r["repo"] for r in counted(tasks, reader, NOW)["repos"]]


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
    found = counted(tasks, Reader(("t-old", kind, 2, payload)), NOW)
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


def test_a_busy_repo_never_hides_a_quiet_one() -> None:
    tasks = [task("t-quiet", "o/quiet", 100), *[task(f"t-{n}", "o/busy", 10 - n) for n in range(4)]]
    found = counted(tasks, Reader(("t-0", "pull_request_merged", 1, {})), NOW)
    assert [(r["repo"], r["contributed_at"], r["total"]) for r in found["repos"]] == [
        ("o/busy", at(1), 4),
        ("o/quiet", at(100), 1),
    ]
    assert found["total"] == 5


def test_a_repo_named_in_two_cases_is_one_repo_with_its_newest_spelling() -> None:
    found = counted([task("t-1", "Acme/API", 5), task("t-2", "acme/api", 2)], Reader(), NOW)
    assert [(r["repo"], r["total"]) for r in found["repos"]] == [("acme/api", 2)]


def test_with_no_pull_request_there_is_no_repo_and_with_no_year_it_is_this_years_days_so_far() -> None:
    found = counted([task("t-1", "o/r", 5, pr_url=None)], Reader(), NOW)
    # January 1 to November 30, 2026: the window a console from before the year draws, ending today.
    assert found == {"days": 334, "year": 2026, "first_year": 2026, "total": 0, "repos": []}
    assert counted([], Reader(), NOW, year=2024)["days"] == 366


def test_a_reopened_tasks_pull_request_counts_by_its_own_opening_not_the_earlier_ones() -> None:
    """Its issue opened again after its first pull request merged, and its new work opened a second one."""
    first, second = "https://github.com/o/r/pull/1", "https://github.com/o/r/pull/2"
    reopened = task("t-r", "o/r", 10, pr_url=second)
    reader = Reader(
        ("t-r", "pull_request_opened", 9, {"pr_url": first}),
        ("t-r", "pull_request_merged", 8, {"pr_url": first}),
        ("t-r", "pull_request_opened", 3, {"pr_url": second}),
    )

    [repo] = counted([reopened], reader, NOW)["repos"]

    assert (repo["total"], repo["contributed_at"]) == (1, at(3))


CHICAGO = "America/Chicago"


def day_of(found: dict, repo: str = "o/r") -> dict[str, dict]:
    [shown] = [r for r in found["repos"] if r["repo"] == repo]
    return {d["date"]: d for d in shown["days"]}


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
    days = day_of(counted(tasks, reader, NOW))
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
    found = counted(tasks, reader, NOW)
    assert [day_of(found, r).get("2026-11-30", {}).get("goals_met") for r in ("o/a", "o/b", "o/c")] == [1, 1, None]


def test_a_zone_that_names_none_is_refused() -> None:
    with pytest.raises(activity.UnknownZone, match="Reload the page"):
        counted([], Reader(), NOW, "Mars/Olympus")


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
        found = counted([pull], reader, NOW, year=year)
        assert (found["year"], found["total"]) == (year, 1)
        assert sum(d[kind] for d in found["repos"][0]["days"]) == 1
        assert all(d["date"].startswith(str(year)) for d in found["repos"][0]["days"])


def test_an_event_just_after_new_year_in_utc_is_in_the_year_before_in_a_zone_behind_it() -> None:
    pull = task("t-1", "o/r", 0, created_at="2025-12-20T10:00:00+00:00")
    reader = at_time(("t-1", "pull_request_merged", "2026-01-01T03:00:00+00:00"))
    found = counted([pull], reader, NOW, tz=CHICAGO, year=2025)
    assert day_of(found)["2025-12-31"]["merged"] == 1
    assert counted([pull], reader, NOW, tz=CHICAGO, year=2026)["total"] == 0
    assert set(day_of(counted([pull], reader, NOW, year=2026))) == {"2026-01-01"}, "UTC with no zone"
    # A merge's day is read apart from every other kind's.
    opened = at_time(("t-1", "pull_request_opened", "2026-01-01T03:00:00+00:00"))
    assert set(day_of(counted([pull], opened, NOW, tz=CHICAGO, year=2025))) == {"2025-12-31"}


def test_a_year_shows_only_pull_requests_with_a_contribution_in_it_and_first_year_is_the_oldest_ones() -> None:
    old = task("t-old", "o/old", 0, created_at="2024-05-01T10:00:00+00:00")
    new = task("t-new", "o/new", 5)
    found = counted([old, new], at_time(), NOW, year=2026)
    assert [r["repo"] for r in found["repos"]] == ["o/new"]
    assert found["first_year"] == 2024
    assert counted([old, new], at_time(), NOW, year=2025)["repos"] == []
    unopened = task("t-none", "o/r", 0, created_at="2022-01-01T10:00:00+00:00", pr_url=None)
    assert counted([unopened, old, new], at_time(), NOW, year=2026)["first_year"] == 2024, "no pull request"


@pytest.mark.parametrize("year", [1999, 2027])
def test_a_year_before_2000_or_after_this_one_is_refused_by_name(year: int) -> None:
    with pytest.raises(activity.UnknownYear, match=str(year)):
        counted([], Reader(), NOW, year=year)


def test_an_event_counts_in_the_year_it_is_dated_in_whatever_year_its_task_was_created_in() -> None:
    old = task("t-old", "o/old", 0, created_at="2024-06-01T10:00:00+00:00")
    reader = at_time(
        ("t-old", "pull_request_opened", "2024-06-01T11:00:00+00:00"),
        ("t-old", "pull_request_reviewed", "2025-03-04T10:00:00+00:00"),
        ("t-old", "pull_request_merged", "2026-02-05T10:00:00+00:00"),
        ("t-old", "attempt_finished", "2025-07-01T10:00:00+00:00"),
    )
    by_year = {year: counted([old], reader, NOW, year=year) for year in (2024, 2025, 2026)}
    assert {year: list(day_of(found, "o/old")) for year, found in by_year.items()} == {
        2024: ["2024-06-01"],
        2025: ["2025-03-04"],
        2026: ["2026-02-05"],
    }, "a run is no activity, so it adds no day"
    assert day_of(by_year[2025], "o/old")["2025-03-04"]["reviews"] == 1
    assert day_of(by_year[2026], "o/old")["2026-02-05"]["merged"] == 1
    assert [found["total"] for found in by_year.values()] == [1, 1, 1], "a review alone shows the pull request"
    quiet = counted([old], at_time(("t-old", "pull_request_opened", "2024-06-01T11:00:00+00:00")), NOW)
    assert quiet["repos"] == [], "an event in another year does not count"


def test_a_goal_met_alone_shows_its_repo_in_that_year() -> None:
    old = task("t-1", "o/r", 0, created_at="2025-05-01T10:00:00+00:00", goal_id="g-1")
    reader = at_time(("t-1", "pull_request_opened", "2025-05-01T11:00:00+00:00"))
    reader.events.append(
        {
            "position": 9,
            "task_id": "",
            "event_type": "goal_met",
            "time_utc": "2026-01-10T10:00:00+00:00",
            "payload": {"goal_id": "g-1"},
            "goal_id": "g-1",
        }
    )
    found = counted([old], reader, NOW, year=2026)
    assert [(r["repo"], r["total"]) for r in found["repos"]] == [("o/r", 0)]
    assert day_of(found)["2026-01-10"]["goals_met"] == 1


# The pull requests merged, in every repo and all time, for the chart at the top of the Activity tab.


def merged_reader(*merges: tuple[str, str]) -> Reader:
    """A reader holding each task's pull request opening and, for each (task, time), its merge at that time."""
    tasks_seen = {task_id for task_id, _ in merges}
    return at_time(
        *[(t, "pull_request_opened", "2020-01-01T10:00:00+00:00") for t in sorted(tasks_seen)],
        *[(t, "pull_request_merged", when) for t, when in merges],
    )


def test_merged_counts_each_repos_merges_per_day_from_the_first_one_to_today_and_a_task_with_no_merge_counts_nothing():
    tasks = [task("t-1", "o/a", 90), task("t-2", "o/a", 80), task("t-3", "o/b", 70), task("t-4", "o/b", 60)]
    reader = merged_reader(
        ("t-1", "2026-11-28T10:00:00+00:00"), ("t-2", "2026-11-30T09:00:00+00:00"), ("t-3", "2026-11-30T10:00:00+00:00")
    )
    reader.events.append({**reader.events[0], "position": 99, "task_id": "t-4", "event_type": "pull_request_closed"})

    assert merged_of(tasks, reader, NOW) == {
        "total": 3,
        "bucket": "day",
        "from": "2026-11-28",
        "to": "2026-11-30",
        "buckets": ["2026-11-28", "2026-11-29", "2026-11-30"],
        "repos": [
            {"repo": "o/a", "total": 2, "merged": [1, 0, 1]},
            {"repo": "o/b", "total": 1, "merged": [0, 0, 1]},
        ],
    }


def test_merged_over_90_days_is_counted_a_week_at_a_time_from_the_monday_of_the_first_merge():
    # NOW is Monday 2026-11-30. The first merge, 100 days before it, is Sunday 2026-08-23: its week began on the 17th.
    reader = merged_reader(("t-1", "2026-08-23T10:00:00+00:00"), ("t-2", "2026-08-24T10:00:00+00:00"))
    reader.events += merged_reader(("t-3", "2026-11-30T10:00:00+00:00")).events
    for n, event in enumerate(reader.events, start=1):
        event["position"] = n
    found = merged_of([task("t-1", "o/a", 0), task("t-2", "o/a", 0), task("t-3", "o/b", 0)], reader, NOW)

    assert (found["bucket"], found["from"], found["total"]) == ("week", "2026-08-23", 3)
    assert found["buckets"][:2] == ["2026-08-17", "2026-08-24"] and found["buckets"][-1] == "2026-11-30"
    assert len(found["buckets"]) == 16
    [a, b] = found["repos"]
    assert (a["repo"], a["merged"][:2], sum(a["merged"])) == ("o/a", [1, 1], 2)
    assert (b["repo"], b["merged"][-1], sum(b["merged"])) == ("o/b", 1, 1)


def test_merged_over_two_years_is_counted_a_month_at_a_time():
    reader = merged_reader(("t-1", "2024-05-10T10:00:00+00:00"), ("t-2", "2026-11-02T10:00:00+00:00"))
    found = merged_of([task("t-1", "o/r", 0), task("t-2", "o/r", 0)], reader, NOW)

    assert found["bucket"] == "month"
    assert found["buckets"][0] == "2024-05-01" and found["buckets"][-1] == "2026-11-01"
    assert len(found["buckets"]) == 31
    assert found["repos"] == [{"repo": "o/r", "total": 2, "merged": [1, *[0] * 29, 1]}]


@pytest.mark.parametrize(("days", "bucket"), [(90, "day"), (91, "week"), (730, "week"), (731, "month")])
def test_the_bucket_follows_the_span_from_the_first_merge_to_today(days: int, bucket: str) -> None:
    first = (NOW - timedelta(days=days - 1)).isoformat()
    found = merged_of([task("t-1", "o/r", 0)], merged_reader(("t-1", first)), NOW)
    assert found["bucket"] == bucket


def test_merged_dates_each_merge_in_the_viewers_zone_and_takes_the_newest_spelling_of_a_repo():
    # 00:30 UTC on the 30th is the evening of the 29th in Chicago.
    reader = merged_reader(("t-1", "2026-11-30T00:30:00+00:00"), ("t-2", "2026-11-30T10:00:00+00:00"))
    tasks = [task("t-1", "Acme/API", 9), task("t-2", "acme/api", 2)]
    found = merged_of(tasks, reader, NOW, CHICAGO)
    assert (found["from"], found["buckets"]) == ("2026-11-29", ["2026-11-29", "2026-11-30"])
    assert found["repos"] == [{"repo": "acme/api", "total": 2, "merged": [1, 1]}]


def test_with_no_merge_there_is_nothing_to_draw():
    found = merged_of([task("t-1", "o/r", 5), task("t-2", "o/r", 5, pr_url=None)], merged_reader(), NOW)
    assert found == {"total": 0, "bucket": "day", "from": "2026-11-30", "to": "2026-11-30", "buckets": [], "repos": []}


def _recorded(reader: Reader) -> list[dict]:
    """What each read of this reader's events asks for, from now on."""
    asked: list[dict] = []
    real = reader.read

    def recording(from_position: int = 0, limit: int = 500, before_position: int | None = None, **filters: str):
        asked.append(filters)
        return real(from_position, limit, before_position, **filters)

    reader.read = recording  # type: ignore[method-assign]
    return asked


def test_both_answers_count_one_read_and_agree_on_the_merges():
    reader = merged_reader(("t-1", "2026-03-04T10:00:00+00:00"), ("t-2", "2026-11-29T10:00:00+00:00"))
    asked = _recorded(reader)
    tasks = [task("t-1", "o/r", 0, created_at="2026-03-01T10:00:00+00:00"), task("t-2", "o/r", 30)]
    found = activity.facts(tasks, reader)
    assert asked == [{"task_id": "t-1,t-2", "event_type": ",".join(activity.EVENT_TYPES)}]

    year = activity.activity(found, NOW, year=2026)
    assert sum(d["merged"] for d in year["repos"][0]["days"]) == activity.merged(found, NOW)["total"] == 2
    assert len(asked) == 1, "a count reads nothing more"


def test_many_tasks_are_read_whole_in_one_read_and_another_tasks_or_goals_events_are_left_out():
    many = activity.TASKS_PER_READ + 1
    tasks = [task(f"t-{n}", "o/r", 5, goal_id=f"g-{n}") for n in range(many)]
    reader = Reader(
        ("t-0", "pull_request_merged", 1, {"summary": "Long text."}),
        ("t-other", "pull_request_merged", 1, {}),
        ("", "goal_met", 1, {"goal_id": "g-0"}),
        ("", "goal_met", 1, {"goal_id": "g-other"}),
    )
    asked = _recorded(reader)
    found = activity.facts(tasks, reader)
    assert [sorted(filters) for filters in asked] == [["event_type"], ["event_type"]], "no read for each hundred"
    assert list(found.events) == ["t-0"] and [activity.goal_of(e) for e in found.met] == ["g-0"]
    assert found.events["t-0"][0]["payload"] == {}, "text no count reads is not kept"
    assert activity.merged(found, NOW)["total"] == 1
