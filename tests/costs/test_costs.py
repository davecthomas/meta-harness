"""Costs gathered from their sources into one place, and served as a time series with a trend.

The series math runs alone. The harvests and the API run against Postgres with fakes for the event service,
the Task API and BigQuery: no model, no Google Cloud.
"""

import asyncio
import json
import logging
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from meta_harness import said as plain_words
from meta_harness import db, migrations
from meta_harness.costs import api as costs_api
from meta_harness.costs import cloud_source, model_source, series, store
from meta_harness.planner.service import create_app
import goal_rows

OPERATOR = {"Authorization": "Bearer op-key"}
# The deployment's own project, whose rows of a shared billing account's bill are its costs.
OWN_PROJECT = "muxxy-prod"
SERVICE = {"Authorization": "Bearer svc-key"}


def test_days_fall_into_buckets_of_a_day_a_week_or_a_month_with_none_left_out():
    assert series.bucket_start(date(2026, 11, 11), "week") == date(2026, 11, 9)
    assert series.bucket_start(date(2026, 11, 11), "month") == date(2026, 11, 1)
    assert series.buckets(date(2026, 11, 9), date(2026, 11, 11), "day") == [
        date(2026, 11, 9),
        date(2026, 11, 10),
        date(2026, 11, 11),
    ]
    assert series.buckets(date(2026, 10, 30), date(2026, 12, 2), "month") == [
        date(2026, 10, 1),
        date(2026, 11, 1),
        date(2026, 12, 1),
    ]


def test_a_span_runs_from_its_first_day_to_the_last_and_folds_each_days_value_into_its_bucket():
    last = date(2026, 11, 30)
    span = series.span_of([date(2026, 11, 28), date(2026, 12, 1), date(2026, 11, 29)], last)
    assert (span.first, span.last, span.bucket) == (date(2026, 11, 28), last, "day")
    assert span.served() == {
        "bucket": "day",
        "from": "2026-11-28",
        "to": "2026-11-30",
        "buckets": ["2026-11-28", "2026-11-29", "2026-11-30"],
    }
    # A day outside the span is left out, and whole numbers add up to whole numbers.
    folded = span.fold({date(2026, 11, 28): 2, date(2026, 11, 30): 1, date(2026, 12, 1): 5, date(2026, 11, 27): 4})
    assert folded == [2, 0, 1] and all(isinstance(v, int) for v in folded)
    assert span.fold({date(2026, 11, 29): 0.25}) == [0, 0.25, 0]

    weeks = series.span_of([last - timedelta(days=100)], last)
    assert weeks.bucket == "week" and weeks.fold({last - timedelta(days=100): 1, last: 2})[::15] == [1, 2]

    nothing = series.span_of([date(2026, 12, 1)], last)
    assert (nothing.first, nothing.starts, nothing.fold({last: 1})) == (last, [], [])


def test_the_trend_is_the_least_squares_line_through_the_buckets_totals():
    assert series.trend([1.0, 2.0, 3.0, 4.0]) == {"slope": 1.0, "start": 1.0, "end": 4.0}
    flat = series.trend([5.0, 5.0, 5.0])
    assert flat["slope"] == 0 and flat["start"] == flat["end"] == 5.0
    assert series.trend([7.0]) is None, "one bucket has no trend"


def test_each_figure_moves_at_its_own_rate_from_the_trend():
    """Daily totals 10, 12, 14, 16: the trend rises $2 a day. Two tasks merged on day 0 and one on day 2."""
    found = series.rates([10.0, 12.0, 14.0, 16.0], [2, 0, 1, 0], [0] * 4, 4, "day")
    # The 4-day total moves by 4 buckets of $2; the daily average by that over 4 days; the month by $2 times 30.
    assert found["total"] == 8.0 and found["daily_average"] == 2.0 and found["projected_month"] == 60.0
    # Cost per merged task: $5 on day 0 and $14 on day 2, the days with one: $4.50 a day.
    assert found["per_delivered"] == 4.5
    weekly = series.rates([70.0, 56.0], [3, 3], [0] * 2, 14, "week")
    assert weekly["total"] == -28.0 and weekly["daily_average"] == -2.0 and weekly["projected_month"] == -60.0
    assert series.rates([5.0], [1], [1], 1, "day") == {
        "total": None,
        "daily_average": None,
        "projected_month": None,
        "per_delivered": None,
        "per_active_user": None,
    }, "one bucket has no trend"
    assert series.rates([5.0, 6.0], [1, 0], [0] * 2, 2, "day")["per_delivered"] is None, "one bucket with a merged task"


def test_the_cost_per_active_user_moves_at_the_slope_through_each_buckets_cost_per_user_day():
    """Costs 10, 24, 30 over 1, 2 and 0 user-days: $10 a day on day 0 and $12 on day 1, so $2 a day more."""
    found = series.rates([10.0, 24.0, 30.0], [0] * 3, [1, 2, 0], 3, "day")
    assert found["per_active_user"] == 2.0
    assert series.rates([10.0, 24.0], [0, 0], [1, 0], 2, "day")["per_active_user"] is None, "one bucket with users"
    assert series.rates([10.0, 24.0], [0, 0], [1, 2], 2, "hour")["per_active_user"] is None, "hours have no user-days"
    days = [(date(2026, 12, 1), "a@x.com"), (date(2026, 12, 2), "a@x.com"), (date(2026, 12, 2), "b@x.com")]
    assert series.active_by_bucket(days, date(2026, 12, 1), date(2026, 12, 3), "day") == [1, 2, 0]
    assert series.active_by_bucket(days, date(2026, 12, 1), date(2026, 12, 3), "month") == [3]


def test_each_bucket_counts_its_merged_tasks_once():
    day = date(2026, 11, 9)
    rows = [
        (day, "t-1", Decimal(1)),
        (day, "t-1", Decimal(2)),
        (day, "t-2", Decimal(1)),
        (date(2026, 11, 10), "t-1", Decimal(1)),
    ]
    assert series.delivered_by_bucket(rows, {"t-1"}, day, date(2026, 11, 10), "day") == [1, 1]
    assert series.delivered_by_bucket(rows, {"t-1"}, day, date(2026, 11, 10), "week") == [1]


def test_a_series_per_value_dearest_first_with_the_rest_folded_into_other():
    rows = [(date(2026, 11, 9), f"m{n}", Decimal(n + 1)) for n in range(9)]
    rows.append((date(2026, 11, 10), "m8", Decimal("0.5")))
    built = series.build(rows, date(2026, 11, 9), date(2026, 11, 10), "day")
    assert built["buckets"] == ["2026-11-09", "2026-11-10"]
    assert [s["key"] for s in built["series"]] == ["m8", "m7", "m6", "m5", "m4", "m3", "m2", "other"]
    assert built["series"][0]["usd"] == [9.0, 0.5] and built["series"][-1]["usd"] == [3.0, 0.0]
    assert built["totals"] == [45.0, 0.5]


@pytest.fixture(scope="module", autouse=True)
def migrated():
    try:
        with db.connect() as conn:
            migrations.apply(conn)
    except Exception as err:  # noqa: BLE001
        pytest.skip(f"no Postgres at {db.database_url()}: {err}")


@pytest.fixture
def clean():
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM costs.daily_cost")
        conn.execute("DELETE FROM costs.hourly_cost")
        conn.execute("DELETE FROM costs.harvest")
        conn.execute("DELETE FROM costs.counted_event")
        conn.execute("DELETE FROM costs.calls_counted_from")
        conn.execute("DELETE FROM planner.model_spend")


class Events:
    def __init__(self):
        self.events: list[dict] = []

    def emit(self, event_type, payload=None, **fields):
        return self.add(event_type, payload or {}, **fields)

    def add(self, event_type, payload, day="2026-11-10", **fields):
        event = {
            "position": len(self.events) + 1,
            "event_type": event_type,
            "payload": payload,
            "time_utc": f"{day}T12:00:00+00:00",
            **fields,
        }
        self.events.append(event)
        return str(event["position"])

    def read(self, from_position=0, limit=500, before_position=None, **filters):
        kinds = filters.get("event_type", "").split(",")
        found = [e for e in self.events if e["position"] > from_position and e["event_type"] in kinds][:limit]
        return {"events": found}


class Tasks:
    def __init__(self, tasks: dict[str, dict]):
        self.tasks = tasks

    def get(self, task_id):
        return self.tasks[task_id]

    def list(self, statuses=None, goal_id=None, limit=100):
        return []

    def page(self, statuses=None, goal_id=None, limit=25, offset=0, brief=False, pr=None):
        return {"tasks": [], "total": 0, "offset": offset, "limit": limit}


TASKS = {
    "t-1": {"id": "t-1", "title": "Fix it", "goal_id": "g-a", "repo": "o/r", "task_type": "bug", "caller": "planner"},
    "t-2": {"id": "t-2", "title": "Plan", "goal_id": "g-b", "repo": "o/r", "task_type": "plan", "caller": "planner"},
}
GOALS = {
    "g-a": {"id": "g-a", "created_by": "dave@example.com", "title": "Saves", "statement": "x", "repos": ["o/r"]},
    "g-b": {"id": "g-b", "created_by": "pat@example.com", "title": "Exports", "statement": "x", "repos": ["o/r"]},
}


def _events() -> Events:
    events = Events()
    sonnet, opus = "harness:pi-lean/claude:claude-sonnet-5", "harness:pi-review/claude:claude-opus-5-5"
    events.add("attempt_finished", {"spent_usd": "2.50", "candidate": sonnet, "tier": "standard"}, task_id="t-1")
    events.add("attempt_finished", {"spent_usd": "0.75", "candidate": opus, "tier": "review"}, task_id="t-1")
    events.add("attempt_finished", {"spent_usd": "1.25", "candidate": sonnet}, "2026-11-11", task_id="t-2")
    events.add("goal_titled", {"goal_id": "g-a", "model": "claude:claude-haiku-5", "usd_cost": "0.01"}, "2026-11-11")
    return events


def _harvest(events: Events) -> int:
    with db.connect(autocommit=True) as conn:
        return model_source.harvest(conn, events, TASKS.get, GOALS.get)


def _total() -> Decimal:
    with db.connect(autocommit=True) as conn:
        return conn.execute("SELECT coalesce(sum(usd), 0) FROM costs.daily_cost").fetchone()[0]


def test_hours_fall_into_buckets_of_an_hour_with_none_left_out():
    start = datetime(2026, 11, 10, 22, tzinfo=UTC)
    assert series.buckets(start, start + timedelta(hours=3), "hour") == [start + timedelta(hours=n) for n in range(4)]
    assert series.bucket_start(datetime(2026, 11, 10, 22, 41, 7, tzinfo=UTC), "hour") == start
    rows = [(start, "a", Decimal("1")), (start + timedelta(hours=2), "b", Decimal("3"))]
    built = series.build(rows, start, start + timedelta(hours=2), "hour")
    assert built["buckets"][0] == "2026-11-10T22:00:00+00:00" and built["totals"] == [1.0, 0.0, 3.0]


def test_the_day_line_at_each_hour_is_what_the_24_hours_up_to_it_cost():
    day = datetime(2026, 11, 10, tzinfo=UTC)
    rows = [
        (day - timedelta(hours=1), "a", Decimal("4")),  # the evening before, still in the first hours' day
        (day + timedelta(hours=5), "a", Decimal("1")),
        (day + timedelta(hours=5), "b", Decimal("2")),
        (day + timedelta(hours=30), "c", Decimal("8")),  # a value build folded into other
    ]
    line = series.trailing(rows, day, day + timedelta(hours=47), ["a", "b", "other"])
    a, b, other = (s["usd"] for s in line["series"])
    assert len(line["hours"]) == 48 and line["hours"][0] == "2026-11-10T00:00:00+00:00"
    assert a[0] == 4.0 and a[5] == 5.0 and a[22] == 5.0 and a[23] == 1.0, "the evening before leaves at 23:00"
    assert b[4] == 0.0 and b[5] == 2.0 and b[28] == 2.0 and b[29] == 0.0
    assert other[30] == 8.0 and line["totals"][23] == 3.0, "hour 23's line is the first day's own total"


def test_two_harvests_at_once_count_each_event_once(clean):
    from concurrent.futures import ThreadPoolExecutor

    events = _events()
    with ThreadPoolExecutor(2) as pool:
        counts = [f.result() for f in [pool.submit(_harvest, events) for _ in range(2)]]
    assert sorted(counts) == [0, 4]
    assert _total() == Decimal("4.51")


def test_an_event_committed_below_the_cursor_is_counted_once(clean):
    events = _events()
    late = events.events.pop(1)  # position 2 commits after position 3
    assert _harvest(events) == 3
    events.events.insert(1, late)
    assert _harvest(events) == 1
    assert _harvest(events) == 0
    assert _total() == Decimal("4.51")


def test_a_stored_position_with_no_counted_events_is_not_counted_again(clean):
    events = _events()
    with db.connect(autocommit=True) as conn:
        store.add(conn, model_source.SOURCE, [], 4)  # a position from before events were marked counted
    events.add("attempt_finished", {"spent_usd": "1.00", "candidate": "claude:m"}, task_id="t-1")
    assert _harvest(events) == 1
    assert _total() == Decimal("1.00")


def test_model_cost_is_harvested_once_from_the_events_that_record_it(clean):
    events = _events()
    assert _harvest(events) == 4
    assert _harvest(events) == 0, "what was counted is not counted again"
    events.add("attempt_finished", {"spent_usd": "1", "candidate": "x/claude:claude-sonnet-5"}, task_id="t-1")
    assert _harvest(events) == 1

    with db.connect(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT day::text, item, goal_id, task_id, model, engine, operator, usd FROM costs.daily_cost "
            "ORDER BY day, item, goal_id"
        ).fetchall()
    assert rows == [
        ("2026-11-10", "review", "g-a", "t-1", "claude-opus-5-5", "claude", "dave@example.com", Decimal("0.75")),
        # The task's own two runs on one day and model are one row.
        ("2026-11-10", "task", "g-a", "t-1", "claude-sonnet-5", "claude", "dave@example.com", Decimal("3.50")),
        ("2026-11-11", "planning", "g-a", "", "claude-haiku-5", "claude", "dave@example.com", Decimal("0.01")),
        ("2026-11-11", "planning", "g-b", "t-2", "claude-sonnet-5", "claude", "pat@example.com", Decimal("1.25")),
    ]


def test_a_routes_classifier_cost_is_counted_once_in_both_tables(clean):
    events = Events()
    routed = {"route_no": 1, "classifier_usd": "0.002", "classifier": "claude:claude-haiku-5"}
    events.add("task_routed", routed, task_id="t-1")
    events.add("task_routed", {**routed, "classifier_usd": "0", "route_no": 2}, task_id="t-1")
    with db.connect(autocommit=True) as conn:
        for hourly in (False, True):
            model_source.harvest(conn, events, TASKS.get, GOALS.get, hourly=hourly)
            assert model_source.harvest(conn, events, TASKS.get, GOALS.get, hourly=hourly) == 0
        for table in ("daily_cost", "hourly_cost"):
            rows = conn.execute(f"SELECT goal_id, model, engine, activity, usd FROM costs.{table}").fetchall()
            assert rows == [("g-a", "claude-haiku-5", "claude", "classify", Decimal("0.002"))]


def test_the_hourly_harvest_puts_each_cost_in_its_hour_and_fills_the_hours_of_costs_counted_before(clean):
    events = _events()
    events.add(
        "attempt_finished",
        {"spent_usd": "0.40", "candidate": "x/claude:m"},
        task_id="t-1",
        time_utc="2026-11-10T03:15:00+00:00",
    )
    assert _harvest(events) == 5, "the daily harvest ran first, as it did before the hourly table existed"
    with db.connect(autocommit=True) as conn:
        assert model_source.harvest(conn, events, TASKS.get, GOALS.get, hourly=True) == 5, "from the first event"
        assert model_source.harvest(conn, events, TASKS.get, GOALS.get, hourly=True) == 0, "and once"
        hours = conn.execute(
            "SELECT to_char(hour AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24'), sum(usd) FROM costs.hourly_cost "
            "GROUP BY 1 ORDER BY 1"
        ).fetchall()
    assert hours == [
        ("2026-11-10 03", Decimal("0.40")),
        ("2026-11-10 12", Decimal("3.25")),
        ("2026-11-11 12", Decimal("1.26")),
    ]
    assert sum(usd for _, usd in hours) == _total(), "the hours add up to the days"


def test_a_writing_passs_rewrite_is_a_cost_of_its_task_or_of_the_plans_goal(clean):
    events = Events()
    model = "claude:claude-haiku-5"
    events.add("writing_checked", {"kind": "review", "model": model, "usd_cost": "0.004"}, task_id="t-1")
    events.add("writing_checked", {"kind": "issue", "goal_id": "g-a", "model": model, "usd_cost": "0.002"})
    events.add("writing_checked", {"kind": "comment", "model": "", "usd_cost": "0"}, task_id="t-1")

    assert _harvest(events) == 3

    with db.connect(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT item, goal_id, task_id, model, usd FROM costs.daily_cost ORDER BY task_id"
        ).fetchall()
    assert rows == [
        ("writing", "g-a", "", "claude-haiku-5", Decimal("0.002")),
        ("writing", "g-a", "t-1", "claude-haiku-5", Decimal("0.004")),
    ]


def test_sizing_an_issue_is_a_planning_cost_of_its_goal(clean):
    events = Events()
    payload = {"ref": "o/r#7", "goal_id": "g-a", "size": "large", "model": "claude:claude-haiku-5"}
    events.add("issue_sized", {**payload, "usd_cost": "0.003"}, actor="planner")

    assert _harvest(events) == 1

    with db.connect(autocommit=True) as conn:
        rows = conn.execute("SELECT item, goal_id, task_id, repo, model, engine, operator, usd FROM costs.daily_cost")
        assert rows.fetchall() == [
            ("planning", "g-a", "", "o/r", "claude-haiku-5", "claude", "dave@example.com", Decimal("0.003"))
        ]


def test_each_paid_sizing_is_counted_when_the_same_task_or_issue_is_sized_again(clean):
    """A plan's task sized again after a planner restart had the first sizing's event id, so the second cost was
    dropped. Every sizing the model answered is paid for, so each one is counted."""
    from meta_harness.planner import draft_sizes, sizing

    events = Events()
    model = "claude:claude-haiku-5"
    goal = {"id": "g-a", "repos": ["o/r"]}
    drafts = [{"draft_id": "store", "title": "Build store", "body": "Build it."}]

    async def sizer(issue):
        return sizing.Sized("small", model=model, usd_cost="0.003")

    asyncio.run(draft_sizes.findings(goal, drafts, sizer, events, task_id="t-2"))
    # What a planner restart forgets.
    draft_sizes._sized.pop(goal["id"])
    asyncio.run(draft_sizes.findings(goal, drafts, sizer, events, task_id="t-2"))
    # The sweep and a fix size an issue again with the same text.
    paid = sizing.Sized("small", model=model, usd_cost="0.002")
    sizing.emit_sized(events, "o/r#7", "g-a", paid)
    sizing.emit_sized(events, "o/r#7", "g-a", paid)

    assert _harvest(events) == 4
    with db.connect(autocommit=True) as conn:
        rows = conn.execute("SELECT item, goal_id, usd FROM costs.daily_cost").fetchall()
    assert rows == [("planning", "g-a", Decimal("0.010"))]


def test_a_goals_narratives_and_next_steps_are_a_cost_of_their_own_and_the_overviews_are_no_goals(clean):
    """Narratives were written, and paid for, with no cost recorded anywhere: narrative_written was never
    harvested. With next steps they are the cost of telling the operator about a goal, apart from planning it."""
    events = Events()
    model = "claude:claude-haiku-5"
    wrote = {"persona": "product", "digest": "d", "model": model}
    events.add("narrative_written", {**wrote, "scope": "g-a", "usd_cost": "0.007"})
    events.add("narrative_written", {**wrote, "scope": "overview", "usd_cost": "0.004"})
    events.add("next_steps_written", {"goal_id": "g-a", "digest": "d", "steps": [], "model": model, "usd_cost": "0.02"})

    assert _harvest(events) == 3

    with db.connect(autocommit=True) as conn:
        rows = conn.execute("SELECT item, goal_id, usd FROM costs.daily_cost ORDER BY goal_id, usd").fetchall()
        parts = store.by_goal(conn, date(2026, 11, 1), date(2026, 11, 30))
    assert rows == [("narratives", "", Decimal("0.004")), ("narratives", "g-a", Decimal("0.027"))]
    assert parts == [("g-a", "narratives", Decimal("0.027"))], "a goal's breakdown leaves out what is no goal's"


def test_cloud_cost_is_read_from_the_billing_export_and_restated_days_replace_what_was_there(clean, monkeypatch):
    asked: list[str] = []
    bill = [("2026-11-10", "Compute Engine", "4.20"), ("2026-11-10", "Cloud Run", "0.30")]

    def bigquery(request: httpx.Request) -> httpx.Response:
        if "metadata" in request.url.host:
            return httpx.Response(200, json={"access_token": "t"})
        asked.append(request.content.decode())
        rows = [{"f": [{"v": d}, {"v": s}, {"v": u}]} for d, s, u in bill]
        return httpx.Response(200, json={"jobComplete": True, "rows": rows})

    monkeypatch.setenv(cloud_source.PROJECT_SETTING, OWN_PROJECT)
    with db.connect(autocommit=True) as conn:
        assert cloud_source.harvest(conn, date(2026, 11, 11), httpx.MockTransport(bigquery)) == 0, "no export named"
        monkeypatch.setenv(cloud_source.SETTING, "billing-proj.billing.gcp_billing_export_v1_ABC")
        assert cloud_source.harvest(conn, date(2026, 11, 11), httpx.MockTransport(bigquery)) == 2
        assert "billing-proj.billing.gcp_billing_export_v1_ABC" in asked[0] and "2026-10-01" in asked[0]
        bill[0] = ("2026-11-10", "Compute Engine", "4.35")
        cloud_source.harvest(conn, date(2026, 11, 11), httpx.MockTransport(bigquery))
        assert store.total(conn, date(2026, 11, 1), date(2026, 11, 30), {"source": ["cloud"]}) == Decimal("4.65")

    monkeypatch.setenv(cloud_source.SETTING, "not a table")
    with pytest.raises(RuntimeError, match="MH_BILLING_EXPORT_TABLE must be <project>.<dataset> or"):
        costs_api.check_settings()


def test_named_by_its_dataset_the_export_table_is_found_in_it(clean, monkeypatch):
    tables: list[str] = []
    asked: list[str] = []

    def bigquery(request: httpx.Request) -> httpx.Response:
        if "metadata" in request.url.host:
            return httpx.Response(200, json={"access_token": "t"})
        if request.method == "GET":
            return httpx.Response(200, json={"tables": [{"tableReference": {"tableId": t}} for t in tables]})
        asked.append(request.content.decode())
        return httpx.Response(
            200, json={"jobComplete": True, "rows": [{"f": [{"v": "2026-11-10"}, {"v": "Cloud Run"}, {"v": "0.3"}]}]}
        )

    monkeypatch.setenv(cloud_source.SETTING, "meta-harness-prod.billing_export")
    monkeypatch.setenv(cloud_source.PROJECT_SETTING, OWN_PROJECT)
    with db.connect(autocommit=True) as conn:
        with pytest.raises(cloud_source.CloudCostError, match="has no billing export table") as missing:
            cloud_source.harvest(conn, date(2026, 11, 11), httpx.MockTransport(bigquery))
        said = str(missing.value)
        assert "gcp_billing_export_v1_" in said and "gcp_billing_export_resource_v1_" in said
        assert "Billing, Billing export" in said and "Detailed usage cost" in said

        tables[:] = ["cloud_pricing_export", "gcp_billing_export_resource_v1_ABC"]
        assert cloud_source.harvest(conn, date(2026, 11, 11), httpx.MockTransport(bigquery)) == 1
        assert "`meta-harness-prod.billing_export.gcp_billing_export_resource_v1_ABC`" in asked[-1]
        assert store.total(conn, date(2026, 11, 1), date(2026, 11, 30), {"source": ["cloud"]}) == Decimal("0.3")

        tables[:] = ["gcp_billing_export_resource_v1_ABC", "gcp_billing_export_v1_ABC"]
        assert cloud_source.harvest(conn, date(2026, 11, 11), httpx.MockTransport(bigquery)) == 1
        assert "`meta-harness-prod.billing_export.gcp_billing_export_v1_ABC`" in asked[-1], "standard first"
    for query in asked:
        for column in ("usage_start_time", "service.description", "cost", "credits"):
            assert column in query


def _cloud_read_at(hours_ago: float) -> None:
    """Make the cloud source's last success that long ago."""
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE costs.harvest SET harvested_at = now() - %s * interval '1 hour' WHERE source = 'cloud'",
            (hours_ago,),
        )


def _count_cloud_reads(monkeypatch) -> list[int]:
    reads: list[int] = []

    def read(conn, today) -> int:
        reads.append(1)
        store.add(conn, "cloud", [], 0)  # what a successful read records
        return 0

    monkeypatch.setattr(costs_api.cloud_source, "harvest", read)
    return reads


def test_the_cloud_source_is_read_at_most_once_an_hour_after_a_success(clean, monkeypatch):
    reads = _count_cloud_reads(monkeypatch)
    costs_api.harvest_all(Events(), Tasks(TASKS), GOALS.get)
    assert len(reads) == 1, "never read: read"
    _cloud_read_at(hours_ago=0.5)
    found = costs_api.harvest_all(Events(), Tasks(TASKS), GOALS.get)
    assert len(reads) == 1 and "model" in found and "cloud" not in found
    _cloud_read_at(hours_ago=1.01)
    costs_api.harvest_all(Events(), Tasks(TASKS), GOALS.get)
    assert len(reads) == 2


def test_a_failed_cloud_read_is_tried_again_at_the_next_pass(clean, monkeypatch):
    calls: list[int] = []

    def failing(conn, today):
        calls.append(1)
        raise cloud_source.CloudCostError("BigQuery answered 403")

    monkeypatch.setattr(costs_api.cloud_source, "harvest", failing)
    costs_api.harvest_all(Events(), Tasks(TASKS), GOALS.get)
    costs_api.harvest_all(Events(), Tasks(TASKS), GOALS.get)
    assert len(calls) == 2
    with db.connect(autocommit=True) as conn:
        store.add(conn, "cloud", [], 0)
    _cloud_read_at(hours_ago=0.1)
    with db.connect(autocommit=True) as conn:
        store.failed(conn, "cloud", "later failure")
    costs_api.harvest_all(Events(), Tasks(TASKS), GOALS.get)
    assert len(calls) == 3, "a failure after a success within the hour is tried again"


def test_harvest_now_reads_the_cloud_source_within_the_hour(api, monkeypatch):
    reads = _count_cloud_reads(monkeypatch)
    admin = {**SERVICE, "X-MH-Actor": "dave@example.com", "X-MH-Role": "admin"}
    with db.connect(autocommit=True) as conn:
        store.add(conn, "cloud", [], 0)
    assert api.post("/v1/costs/harvest", headers=admin).status_code == 200
    assert len(reads) == 1


def _warned_at(hours_ago: float, source: str = "cloud") -> None:
    """Make a source's last warned failure that long ago."""
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE costs.harvest SET warned_at = now() - %s * interval '1 hour' WHERE source = %s",
            (hours_ago, source),
        )


def test_a_failure_with_no_pace_is_warned_of_every_time_and_one_recorded_before_any_warning_once(clean):
    with db.connect(autocommit=True) as conn:
        assert [store.failed(conn, "model", "event service answered 503") for _ in range(3)] == [True] * 3
        # A failure recorded before the store kept warnings, as the code before this deploy records one.
        conn.execute("INSERT INTO costs.harvest (source, error) VALUES ('cloud', 'BigQuery answered 403')")
        assert store.failed(conn, "cloud", "BigQuery answered 403", 3600.0) is True
        assert store.failed(conn, "cloud", "BigQuery answered 403", 3600.0) is False


def test_the_same_cloud_failure_is_warned_of_once_an_hour_and_recorded_every_time(clean, monkeypatch, caplog):
    error = ["billing_export has no billing export table"]
    recorded: list[str] = []
    store_failed = store.failed

    def failing(conn, today):
        if error[0] is None:
            store.add(conn, "cloud", [], 0)  # what a successful read records
            return 0
        raise cloud_source.CloudCostError(error[0])

    def failed(conn, source, why, repeat_seconds=0.0):
        recorded.append(why)
        return store_failed(conn, source, why, repeat_seconds)

    monkeypatch.setattr(costs_api.cloud_source, "harvest", failing)
    monkeypatch.setattr(costs_api.store, "failed", failed)

    def harvest() -> list[str]:
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="meta_harness.costs"):
            costs_api.harvest_all(Events(), Tasks(TASKS), GOALS.get)
        return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]

    warned = [w for _ in range(4) for w in harvest()]
    assert warned == ["could not harvest cloud costs: billing_export has no billing export table"]
    assert len(recorded) == 4, "Cost sources sees every failed read"
    with db.connect(autocommit=True) as conn:
        assert store.harvests(conn)["cloud"]["error"] == error[0]

    _warned_at(hours_ago=0.9)
    assert harvest() == [], "within the hour, it is not warned of again"
    _warned_at(hours_ago=1.1)
    assert len(harvest()) == 1, "an hour on, it is warned of again"
    error[0] = "BigQuery answered 403"
    assert len(harvest()) == 1, "a different error is warned of at once"
    error[0] = None
    assert harvest() == []
    _cloud_read_at(hours_ago=2)
    error[0] = "BigQuery answered 403"
    assert len(harvest()) == 1, "after a read that succeeded, the first failure is warned of"
    assert len(recorded) == 8


def test_a_restart_keeps_the_pace_of_the_cloud_warning(clean, monkeypatch, caplog):
    """Every deploy restarts the planner. The planner that starts after it does not say again what the one before
    it said: the time of the last warning is kept with the error in the cost store."""
    error: list[Exception] = [cloud_source.NoExportTable("billing_export has no billing export table yet")]

    def failing(conn, today):
        raise error[0]

    monkeypatch.setattr(costs_api.cloud_source, "harvest", failing)

    def planner_turn() -> list[str]:
        """One harvest by a planner just started: a new app, with nothing kept from the one before."""
        turn = costs_api.register(FastAPI(), lambda: "dave@example.com", Events(), Tasks(TASKS), GOALS.get)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="meta_harness.costs"):
            asyncio.run(turn())
        return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]

    assert planner_turn() == [
        "cloud costs wait for their billing export: billing_export has no billing export table yet"
    ]
    assert planner_turn() == [], "the planner after a deploy keeps the day's pace"
    error[0] = cloud_source.CloudCostError("BigQuery answered 403")
    assert planner_turn() == ["could not harvest cloud costs: BigQuery answered 403"], "a new error is said at once"
    assert planner_turn() == []


def _bigquery_with(tables: list[str], asked: list[str]):
    def bigquery(request: httpx.Request) -> httpx.Response:
        if "metadata" in request.url.host:
            return httpx.Response(200, json={"access_token": "t"})
        if request.method == "GET":
            return httpx.Response(200, json={"tables": [{"tableReference": {"tableId": t}} for t in tables]})
        asked.append(request.content.decode())
        return httpx.Response(
            200, json={"jobComplete": True, "rows": [{"f": [{"v": "2026-11-10"}, {"v": "Cloud Run"}, {"v": "0.3"}]}]}
        )

    return httpx.MockTransport(bigquery)


def test_a_dataset_holding_only_the_detailed_export_table_resolves_to_it(clean, monkeypatch):
    asked: list[str] = []
    tables = ["some_other_table", "gcp_billing_export_resource_v1_ABC"]
    monkeypatch.setenv(cloud_source.SETTING, "meta-harness-prod.billing_export")
    monkeypatch.setenv(cloud_source.PROJECT_SETTING, OWN_PROJECT)
    with db.connect(autocommit=True) as conn:
        assert cloud_source.harvest(conn, date(2026, 11, 11), _bigquery_with(tables, asked)) == 1
    assert "FROM `meta-harness-prod.billing_export.gcp_billing_export_resource_v1_ABC`" in asked[0]


def _bigquery_recording(tables: list[str], requests: list[tuple[str, str, dict]]):
    """A fake BigQuery that records each request as (method, path, body) and answers one day's cost."""

    def bigquery(request: httpx.Request) -> httpx.Response:
        if "metadata" in request.url.host:
            return httpx.Response(200, json={"access_token": "t"})
        body = json.loads(request.content) if request.content else {}
        requests.append((request.method, request.url.path, body))
        if request.method == "GET":
            return httpx.Response(200, json={"tables": [{"tableReference": {"tableId": t}} for t in tables]})
        return httpx.Response(
            200, json={"jobComplete": True, "rows": [{"f": [{"v": "2026-11-10"}, {"v": "Cloud Run"}, {"v": "0.3"}]}]}
        )

    return httpx.MockTransport(bigquery)


def _parameters(body: dict) -> dict[str, str]:
    return {p["name"]: p["parameterValue"]["value"] for p in body["queryParameters"]}


def test_the_query_keeps_only_the_deployments_own_project_of_a_shared_billing_account(clean, monkeypatch):
    """A usage cost export holds every project on the billing account: only this deployment's rows are its costs."""
    requests: list[tuple[str, str, dict]] = []
    monkeypatch.setenv(cloud_source.SETTING, f"{OWN_PROJECT}.billing_export.gcp_billing_export_v1_ABC")
    monkeypatch.setenv(cloud_source.PROJECT_SETTING, OWN_PROJECT)
    with db.connect(autocommit=True) as conn:
        assert cloud_source.harvest(conn, date(2026, 11, 11), _bigquery_recording([], requests)) == 1

    [(method, path, body)] = requests
    assert method == "POST" and path == f"/bigquery/v2/projects/{OWN_PROJECT}/queries"
    assert "project.id = @project" in body["query"] and body["parameterMode"] == "NAMED"
    assert _parameters(body) == {"project": OWN_PROJECT, "first": "2026-10-01"}
    assert "'" not in body["query"].split("WHERE", 1)[1], "values go in as parameters, never into the query's text"


def test_a_view_in_another_project_is_queried_from_the_deployments_project(clean, monkeypatch):
    """The billing team shares a view of this deployment's costs from its own project. The VM may run queries
    only in its own project, so the query runs there and reads the view across projects."""
    requests: list[tuple[str, str, dict]] = []
    monkeypatch.setenv(cloud_source.SETTING, "billing-team.shared_costs.muxxy_costs")
    monkeypatch.setenv(cloud_source.PROJECT_SETTING, OWN_PROJECT)
    with db.connect(autocommit=True) as conn:
        assert cloud_source.harvest(conn, date(2026, 11, 11), _bigquery_recording([], requests)) == 1

    [(method, path, body)] = requests
    assert method == "POST" and path == f"/bigquery/v2/projects/{OWN_PROJECT}/queries"
    assert "FROM `billing-team.shared_costs.muxxy_costs`" in body["query"]
    assert _parameters(body)["project"] == OWN_PROJECT

    # Named by its dataset in the other project: the tables are listed there, and the query still runs here.
    requests.clear()
    monkeypatch.setenv(cloud_source.SETTING, "billing-team.billing_export")
    with db.connect(autocommit=True) as conn:
        cloud_source.harvest(conn, date(2026, 11, 11), _bigquery_recording(["gcp_billing_export_v1_ABC"], requests))
    assert [(m, p) for m, p, _ in requests] == [
        ("GET", "/bigquery/v2/projects/billing-team/datasets/billing_export/tables"),
        ("POST", f"/bigquery/v2/projects/{OWN_PROJECT}/queries"),
    ]
    assert "FROM `billing-team.billing_export.gcp_billing_export_v1_ABC`" in requests[1][2]["query"]


def test_a_named_export_without_the_deployments_project_stops_the_service_naming_it(monkeypatch):
    monkeypatch.delenv(cloud_source.SETTING, raising=False)
    monkeypatch.delenv(cloud_source.PROJECT_SETTING, raising=False)
    costs_api.check_settings()  # no export named: no project needed

    monkeypatch.setenv(cloud_source.SETTING, "billing-team.shared_costs.muxxy_costs")
    with pytest.raises(RuntimeError, match="MH_PROJECT is not set") as unset:
        costs_api.check_settings()
    assert "Set MH_PROJECT to the deployment's project id" in str(unset.value)

    monkeypatch.setenv(cloud_source.PROJECT_SETTING, "Not A Project")
    with pytest.raises(RuntimeError, match="MH_PROJECT is 'Not A Project', not a project id"):
        costs_api.check_settings()

    monkeypatch.setenv(cloud_source.PROJECT_SETTING, OWN_PROJECT)
    costs_api.check_settings()


def test_a_missing_export_table_is_warned_of_once_a_day_and_again_at_once_after_a_read(clean, monkeypatch, caplog):
    asked: list[str] = []
    tables: list[str] = []
    real = cloud_source.harvest
    monkeypatch.setattr(cloud_source, "harvest", lambda conn, today: real(conn, today, _bigquery_with(tables, asked)))
    monkeypatch.setenv(cloud_source.SETTING, "meta-harness-prod.billing_export")
    monkeypatch.setenv(cloud_source.PROJECT_SETTING, OWN_PROJECT)

    def harvest() -> dict:
        return costs_api.harvest_all(Events(), Tasks(TASKS), GOALS.get)

    def warnings() -> int:
        return sum(
            "cloud costs wait for their billing export" in r.getMessage()
            for r in caplog.records
            if r.levelname == "WARNING"
        )

    caplog.set_level("DEBUG", logger="meta_harness.costs")
    for _ in range(4):
        assert harvest()["cloud"].startswith("failed: ")
    assert warnings() == 1, "one warning within the day"
    with db.connect(autocommit=True) as conn:
        cloud = costs_api.sources(conn)["cloud"]
    assert "has no billing export table yet" in cloud["error"], "the panel still shows the last failed read and why"

    _warned_at(hours_ago=1.1)
    harvest()
    assert warnings() == 1, "an hour on, a setup step is still not repeated"

    _warned_at(hours_ago=costs_api.SETUP_WARNING_SECONDS / 3600 + 0.1)
    harvest()
    assert warnings() == 2, "a day on, it is said again"

    tables[:] = ["gcp_billing_export_v1_ABC"]
    assert harvest()["cloud"] == 1
    tables[:] = []
    _cloud_read_at(hours_ago=2)
    harvest()
    assert warnings() == 3, "after a read succeeds, a missing table warns again at once"


@pytest.fixture
def api(clean, monkeypatch):
    class FakeTracker:
        async def list_open(self, repo, label):
            return []

        async def list_assigned(self, repo):
            return []

    async def _no_title(statement: str):
        from meta_harness.planner.drafting import DraftError

        raise DraftError("no model in tests")

    monkeypatch.delenv(cloud_source.SETTING, raising=False)
    _harvest(_events())
    with db.connect(autocommit=True) as conn:
        store.replace(
            conn, "cloud", date(2026, 11, 1), date(2026, 11, 30),
            [store.Cost(day=date(2026, 11, 10), source="cloud", item="Compute Engine", usd=Decimal("4.20"))],
        )  # fmt: skip
    app = create_app(
        Events(), FakeTracker(), Tasks(TASKS), operator_keys={"op-key": "dave@example.com"},
        service_keys={"svc-key": "edge"}, sweep_seconds=0, titler=_no_title,
    )  # fmt: skip
    with TestClient(app) as client:
        yield client


SPAN = {"from": "2026-11-09", "to": "2026-11-11"}


def test_each_goals_cost_says_what_it_is_made_of_most_expensive_first(api):
    seen = api.get("/v1/costs/goals", params=SPAN, headers=OPERATOR)

    assert seen.status_code == 200, seen.text
    found = seen.json()
    assert found["kinds"] == ["planning", "task", "review", "fix", "writing", "narratives"]
    assert [(g["goal_id"], g["total"]) for g in found["goals"]] == [("g-a", 3.26), ("g-b", 1.25)]
    assert found["goals"][0]["parts"] == {"task": 2.5, "review": 0.75, "planning": 0.01}
    # A goal that is gone, as these are from the planner's store, is still listed, named by its id.
    assert found["goals"][0]["title"] == "g-a" and found["goals"][1]["parts"] == {"planning": 1.25}
    backwards = api.get("/v1/costs/goals", params={"from": "2026-11-11", "to": "2026-11-09"}, headers=OPERATOR)
    assert backwards.status_code == 422


def test_an_admin_sees_every_source_as_a_series_with_totals_and_a_trend(api):
    seen = api.get("/v1/costs", params=SPAN, headers=OPERATOR).json()
    assert seen["scope"] == "all" and seen["buckets"] == ["2026-11-09", "2026-11-10", "2026-11-11"]
    assert {s["key"]: s["usd"] for s in seen["series"]} == {"cloud": [0.0, 4.2, 0.0], "model": [0.0, 3.25, 1.26]}
    assert seen["totals"] == [0.0, 7.45, 1.26] and seen["total"] == 8.71
    assert seen["daily_average"] == round(8.71 / 3, 4) and seen["trend"]["slope"] == 0.63
    assert seen["top_tasks"][0] == {"task_id": "t-1", "title": "Fix it", "usd": 3.25}
    assert set(seen["sources"]) == {"model", "cloud", "temporal"} and not seen["sources"]["cloud"]["configured"]

    by_model = api.get("/v1/costs", params={**SPAN, "group_by": "model", "source": "model"}, headers=OPERATOR).json()
    assert {s["key"]: s["total"] for s in by_model["series"]} == {
        "claude-sonnet-5": 3.75,
        "claude-opus-5-5": 0.75,
        "claude-haiku-5": 0.01,
    }
    by_goal = api.get("/v1/costs", params={**SPAN, "group_by": "goal", "kind": "review,task"}, headers=OPERATOR).json()
    assert [s["key"] for s in by_goal["series"]] == ["g-a"] and by_goal["total"] == 3.25
    assert api.get("/v1/costs", params={"from": "2026-11-11", "to": "2026-11-09"}, headers=OPERATOR).status_code == 422


@pytest.fixture
def goals_there():
    """The goals the costs are for, in the planner's store: a user reads a goal's costs when they may read the
    goal (row_rules.py)."""
    with db.connect(autocommit=True) as conn:
        for goal in GOALS.values():
            goal_rows.insert(
                conn,
                goal["created_by"],
                goal_id=goal["id"],
                statement=goal["statement"],
                repos=goal["repos"],
                label=goal["id"],
                on_conflict=True,
            )
    yield
    with db.connect(autocommit=True) as conn:
        conn.execute("DELETE FROM planner.goal WHERE id = ANY(%s)", (list(GOALS),))


def test_a_regular_user_sees_only_the_model_cost_of_their_own_work(api, goals_there):
    as_pat = {**SERVICE, "X-MH-Actor": "pat@example.com", "X-MH-Role": "user"}
    seen = api.get("/v1/costs", params={**SPAN, "source": "cloud,model"}, headers=as_pat).json()
    assert seen["scope"] == "own" and seen["total"] == 1.25, "their planning task, and no cloud cost"
    assert [s["key"] for s in seen["series"]] == ["model"] and set(seen["sources"]) == {"model"}
    assert seen["choices"]["operator"] == [], "no other user's name"
    assert [t["task_id"] for t in seen["top_tasks"]] == ["t-2"]
    assert api.post("/v1/costs/harvest", headers=as_pat).status_code == 403

    as_admin = {**SERVICE, "X-MH-Actor": "dave@example.com", "X-MH-Role": "admin"}
    everything = api.get("/v1/costs", params=SPAN, headers=as_admin).json()
    assert everything["scope"] == "all"
    assert "t-2" in [t["task_id"] for t in everything["top_tasks"]], "an admin's costs are every user's goals'"
    assert everything["choices"]["operator"] == ["dave@example.com", "pat@example.com"]
    pats = api.get("/v1/costs", params={**SPAN, "operator": "pat@example.com"}, headers=as_admin).json()
    assert pats["total"] == 1.25 and pats["choices"]["operator"] == ["dave@example.com", "pat@example.com"], (
        "the user filter still offers every user, to choose back"
    )
    by_goal = api.get("/v1/costs/goals", params=SPAN, headers=as_admin).json()["goals"]
    assert {g["goal_id"] for g in by_goal} == {"g-a", "g-b"}


def test_an_admins_harvest_now_saves_every_users_costs_and_those_of_no_goal(clean, goals_there, monkeypatch):
    """An admin reads their own goals and a sysadmin's (row_rules.py), and the harvest an admin asks for saves
    the costs of every user's goals and of none, as the harvest's own pass does."""
    bill = [store.Cost(day=date(2026, 11, 10), source="cloud", item="Compute Engine", usd=Decimal("4.20"))]

    def read(conn, today) -> int:
        store.replace(conn, "cloud", date(2026, 11, 1), date(2026, 11, 30), bill)
        return len(bill)

    monkeypatch.setattr(costs_api.cloud_source, "harvest", read)
    app = create_app(
        _events(), None, Tasks(TASKS), operator_keys={}, service_keys={"svc-key": "edge"}, sweep_seconds=0
    )  # fmt: skip
    admin = {**SERVICE, "X-MH-Actor": "dave@example.com", "X-MH-Role": "admin"}
    with TestClient(app) as client:
        harvested = client.post("/v1/costs/harvest", headers=admin)

    assert harvested.status_code == 200, harvested.text
    assert harvested.json()["harvested"] == {
        "model": 4,
        "model_hours": 4,
        "calls": 0,
        "call_hours": 0,
        "gateway": 0,
        "gateway_hours": 0,
        "runs": 0,
        "cloud": 1,
    }
    with db.connect(autocommit=True) as conn:
        rows = conn.execute(
            "SELECT source, goal_id, operator, sum(usd) FROM costs.daily_cost GROUP BY 1, 2, 3 ORDER BY 1, 2"
        ).fetchall()
    assert rows == [
        ("cloud", "", "", Decimal("4.20")),
        ("model", "g-a", "dave@example.com", Decimal("3.26")),
        ("model", "g-b", "pat@example.com", Decimal("1.25")),
    ]


def test_a_bad_harvest_setting_falls_back_to_the_default_and_says_so(monkeypatch):
    from meta_harness import fallback

    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setenv(costs_api.HARVEST_SETTING, "often")
    assert costs_api.harvest_seconds() == costs_api.DEFAULT_HARVEST_SECONDS
    assert fallback.DEFAULTED[costs_api.HARVEST_SETTING]["value"] == "often"
    monkeypatch.setenv(costs_api.HARVEST_SETTING, "0")
    assert costs_api.harvest_seconds() == 0
    assert uuid.uuid4()


def test_a_harvest_reads_from_the_first_of_the_previous_month_where_google_fills_a_new_export_from():
    assert cloud_source.first_day(date(2026, 11, 11)) == date(2026, 10, 1)
    assert cloud_source.first_day(date(2026, 3, 31)) == date(2026, 2, 1)
    assert cloud_source.first_day(date(2026, 1, 5)) == date(2025, 12, 1)


def test_a_filters_choices_are_not_narrowed_by_its_own_value(api):
    picked = api.get(
        "/v1/costs", params={**SPAN, "source": "cloud", "model": "claude-opus-5-5"}, headers=OPERATOR
    ).json()
    assert picked["choices"]["source"] == ["cloud", "model"], "the source filter still offers both, to choose back"
    assert picked["choices"]["kind"] == ["Compute Engine"], "within the cloud source, its billed services"


# Each task's issue labels and pull request outcome, as the planner gives them to the cost API.
FACTS = {
    "t-1": {"labels": ["bug", "saves"], "outcome": "merged"},
    "t-2": {"labels": ["bug"], "outcome": "open"},
}


@pytest.fixture
def by_facts(clean, monkeypatch):
    from fastapi import FastAPI

    monkeypatch.delenv(cloud_source.SETTING, raising=False)
    _harvest(_events())
    with db.connect(autocommit=True) as conn:
        store.replace(
            conn, "cloud", date(2026, 11, 1), date(2026, 11, 30),
            [store.Cost(day=date(2026, 11, 10), source="cloud", item="Compute Engine", usd=Decimal("4.20"))],
        )  # fmt: skip
    app = FastAPI()
    plain_words.install_scrubber(app)  # as every service does, so an error is text a person reads
    costs_api.register(app, lambda: "dave@example.com", Events(), Tasks(TASKS), GOALS.get, lambda: FACTS)
    with TestClient(app) as client:
        yield client


def test_costs_are_filtered_by_the_labels_of_a_tasks_issue_and_its_pull_requests_outcome(by_facts):
    def seen(**params) -> dict:
        response = by_facts.get("/v1/costs", params={**SPAN, **params})
        assert response.status_code == 200, response.text
        return response.json()

    merged = seen(outcome="merged")
    assert merged["total"] == 3.25 and [t["task_id"] for t in merged["top_tasks"]] == ["t-1"]
    assert seen(outcome="merged,open")["total"] == 4.5
    assert seen(label="bug")["total"] == 4.5 and seen(label="saves")["total"] == 3.25
    assert seen(label="saves", outcome="open")["total"] == 0, "both filters hold"
    assert seen(label="nobody-uses-this")["total"] == 0
    assert seen(source="model")["choices"]["label"] == ["bug", "saves"]
    assert seen(source="model", outcome="open")["choices"]["outcome"] == ["merged", "open"], "not narrowed by itself"
    assert by_facts.get("/v1/costs", params={**SPAN, "outcome": "abandoned"}).status_code == 422


def test_cost_per_delivered_task_divides_everything_spent_among_the_tasks_whose_pull_request_merged(by_facts):
    everything = by_facts.get("/v1/costs", params=SPAN).json()
    assert everything["delivered"] == 1, "t-1 merged; t-2 is still open"
    assert everything["per_delivered"] == round(everything["total"], 2), "the cloud bill and t-2's cost included"
    assert everything["total"] > 4.51, "the cloud bill is in the total"
    cloud = by_facts.get("/v1/costs", params={**SPAN, "source": "cloud"}).json()
    assert (cloud["delivered"], cloud["per_delivered"]) == (1, 4.2), "the cloud bill, shared by the task delivered"
    open_only = by_facts.get("/v1/costs", params={**SPAN, "outcome": "open"}).json()
    assert open_only["delivered"] == 0 and open_only["per_delivered"] is None
    assert set(everything["rates"]) == {"total", "daily_average", "projected_month", "per_delivered", "per_active_user"}


def test_a_breakdown_by_label_shares_a_tasks_cost_among_its_labels_so_the_series_add_up(by_facts):
    by_label = by_facts.get("/v1/costs", params={**SPAN, "group_by": "label", "source": "model"}).json()
    assert {s["key"]: s["total"] for s in by_label["series"]} == {"bug": 2.875, "saves": 1.625, "": 0.01}
    assert round(sum(s["total"] for s in by_label["series"]), 4) == by_label["total"] == 4.51
    by_outcome = by_facts.get("/v1/costs", params={**SPAN, "group_by": "outcome", "source": "model"}).json()
    assert {s["key"]: s["total"] for s in by_outcome["series"]} == {"merged": 3.25, "open": 1.25, "": 0.01}


@pytest.fixture
def counted(clean, monkeypatch):
    """The cost API over the harvested costs, with facts that count how often they are gathered, and a harvest
    that reads no event: what a request costs is the store and the facts."""
    from fastapi import FastAPI

    monkeypatch.delenv(cloud_source.SETTING, raising=False)
    _harvest(_events())
    gathered = []

    def facts() -> dict[str, dict]:
        gathered.append(1)
        return FACTS

    monkeypatch.setattr(costs_api, "harvest_all", lambda *args, **kwargs: {})
    app = FastAPI()
    plain_words.install_scrubber(app)
    costs_api.register(app, lambda: "dave@example.com", Events(), Tasks(TASKS), GOALS.get, facts)
    with TestClient(app) as client:
        yield client, gathered


def test_an_answer_and_the_tasks_facts_are_kept_until_the_next_harvest(counted):
    client, gathered = counted
    first = client.get("/v1/costs", params=SPAN).json()
    with db.connect(autocommit=True) as conn:
        store.add(
            conn, "model", [store.Cost(day=date(2026, 11, 10), source="model", item="task", usd=Decimal("1.00"))], 0
        )
    again = client.get("/v1/costs", params=SPAN).json()
    assert again == first and len(gathered) == 1, "the same question between harvests is answered from what was kept"
    other = client.get("/v1/costs", params={**SPAN, "group_by": "model"}).json()
    assert other["total"] == round(first["total"] + 1.0, 4) and len(gathered) == 1, "another question reads the store"

    assert client.post("/v1/costs/harvest").status_code == 200
    assert len(gathered) == 2, "a harvest gathers the facts again"
    fresh = client.get("/v1/costs", params=SPAN).json()
    assert fresh["total"] == round(first["total"] + 1.0, 4) and len(gathered) == 2


def test_an_answer_without_the_tasks_facts_is_not_kept(clean, monkeypatch):
    from fastapi import FastAPI

    monkeypatch.delenv(cloud_source.SETTING, raising=False)
    _harvest(_events())
    calls = []

    def facts() -> dict[str, dict]:
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("the Task API is down")
        return FACTS

    app = FastAPI()
    plain_words.install_scrubber(app)
    costs_api.register(app, lambda: "dave@example.com", Events(), Tasks(TASKS), GOALS.get, facts)
    with TestClient(app) as client:
        without = client.get("/v1/costs", params=SPAN).json()
        assert without["delivered"] is None
        assert client.get("/v1/costs", params=SPAN).json()["delivered"] == 1, "the next request gathers them"


def test_an_admins_kept_answer_is_never_a_users(api, goals_there):
    as_admin = {**SERVICE, "X-MH-Actor": "dave@example.com", "X-MH-Role": "admin"}
    as_pat = {**SERVICE, "X-MH-Actor": "pat@example.com", "X-MH-Role": "user"}
    assert api.get("/v1/costs", params=SPAN, headers=as_admin).json()["scope"] == "all"
    pats = api.get("/v1/costs", params=SPAN, headers=as_pat).json()
    assert pats["scope"] == "own" and pats["total"] == 1.25
    assert api.get("/v1/costs/goals", params=SPAN, headers=as_admin).json()["goals"][0]["goal_id"] == "g-a"
    assert {g["goal_id"] for g in api.get("/v1/costs/goals", params=SPAN, headers=as_pat).json()["goals"]} == {"g-b"}


@pytest.fixture
def hourly(clean, monkeypatch):
    """The cost API over costs harvested into both tables, as an admin."""
    from fastapi import FastAPI

    monkeypatch.delenv(cloud_source.SETTING, raising=False)
    events = _events()
    events.add(
        "attempt_finished",
        {"spent_usd": "0.40", "candidate": "x/claude:m"},
        task_id="t-1",
        time_utc="2026-11-10T03:15:00+00:00",
    )
    _harvest(events)
    with db.connect(autocommit=True) as conn:
        model_source.harvest(conn, events, TASKS.get, GOALS.get, hourly=True)
    app = FastAPI()
    plain_words.install_scrubber(app)
    costs_api.register(app, lambda: "dave@example.com", Events(), Tasks(TASKS), GOALS.get, lambda: FACTS)
    with TestClient(app) as client:
        yield client


def test_the_hour_view_shows_ai_costs_by_the_hour_over_a_week_at_most(hourly):
    seen = hourly.get("/v1/costs", params={**SPAN, "bucket": "hour", "source": "model"})
    assert seen.status_code == 200, seen.text
    found = seen.json()
    assert len(found["buckets"]) == 72 and found["buckets"][3] == "2026-11-09T03:00:00+00:00"
    assert found["totals"][24 + 3] == 0.4 and found["totals"][24 + 12] == 3.25 and found["totals"][48 + 12] == 1.26
    assert found["total"] == 4.91 and found["hourly"] is None

    too_long = hourly.get(
        "/v1/costs", params={"from": "2026-11-01", "to": "2026-11-11", "bucket": "hour", "source": "model"}
    )
    assert too_long.status_code == 422 and "7 days" in too_long.text
    with_cloud = hourly.get("/v1/costs", params={**SPAN, "bucket": "hour"})
    assert with_cloud.status_code == 422 and "AI" in with_cloud.text


def test_the_day_view_of_ai_costs_draws_its_line_at_every_hour_through_each_days_figure(hourly):
    found = hourly.get("/v1/costs", params={**SPAN, "source": "model", "group_by": "model"}).json()
    line = found["hourly"]
    assert len(line["hours"]) == 72 and [s["key"] for s in line["series"]] == [s["key"] for s in found["series"]]
    # Each day's last hour holds the 24 hours that are that day: the day's own figure.
    assert [line["totals"][24 * n + 23] for n in range(3)] == found["totals"] == [0.0, 3.65, 1.26]
    assert line["totals"][24 + 3] == 0.4 and line["totals"][24 + 12] == 3.65 and line["totals"][48 + 3] == 3.25
    assert hourly.get("/v1/costs", params=SPAN).json()["hourly"] is None, "the cloud bill has days alone"


def test_no_percentage_change_from_a_span_too_small_to_compare(api):
    with db.connect(autocommit=True) as conn:
        store.replace(
            conn, "cloud", date(2026, 11, 6), date(2026, 11, 8),
            [store.Cost(day=date(2026, 11, 6), source="cloud", item="Cloud Run", usd=Decimal("0.004"))],
        )  # fmt: skip
    seen = api.get("/v1/costs", params={**SPAN, "source": "cloud"}, headers=OPERATOR).json()
    assert seen["previous_total"] == 0.004 and seen["change_percent"] is None, "a fraction of a cent before is no base"
    with db.connect(autocommit=True) as conn:
        store.replace(
            conn, "cloud", date(2026, 11, 6), date(2026, 11, 8),
            [store.Cost(day=date(2026, 11, 6), source="cloud", item="Cloud Run", usd=Decimal("2.10"))],
        )  # fmt: skip
    # Only a harvest writes the store, and the answers kept from before it go with it.
    assert api.post("/v1/costs/harvest", headers=OPERATOR).status_code == 200
    again = api.get("/v1/costs", params={**SPAN, "source": "cloud"}, headers=OPERATOR).json()
    assert again["change_percent"] == 100.0


def test_an_updates_own_rewrite_is_a_writing_cost_of_its_goal(clean):
    events = Events()
    passed = {"kind": "update", "model": "claude:claude-haiku-5", "usd_cost": "0.001"}
    update = {"goal_id": "g-a", "number": 1, "model": "claude:claude-haiku-5", "usd_cost": "0.02", "writing": passed}
    events.add("goal_update_written", update, "2026-11-11")

    assert _harvest(events) == 1

    with db.connect(autocommit=True) as conn:
        rows = conn.execute("SELECT item, goal_id, usd FROM costs.daily_cost ORDER BY item").fetchall()
    assert rows == [("planning", "g-a", Decimal("0.02")), ("writing", "g-a", Decimal("0.001"))]


def test_the_planners_updates_on_a_goal_are_counted_as_planning_cost(clean):
    events = Events()
    events.add(
        "goal_update_written",
        {"goal_id": "g-a", "number": 1, "model": "claude:claude-haiku-5", "usd_cost": "0.02"},
        "2026-11-11",
    )
    assert _harvest(events) == 1


def test_the_smoke_tasks_local_repo_is_no_repository_on_the_performance_page(api):
    """The Performance page's Repository filter offered /var/lib/meta-harness/smoke/origin.git: the deploy's
    smoke task works in a bare repo on the machine, which is no repo a person works in."""
    smoke = "/var/lib/meta-harness/smoke/origin.git"
    assert model_source.code_host_repo(smoke) == "" and model_source.code_host_repo("o/r") == "o/r"
    # A row harvested before that, with the path in it, is counted as no repo too.
    with db.connect(autocommit=True) as conn:
        store.add(
            conn, "model",
            [store.Cost(day=date(2026, 11, 10), source="model", item="task", task_id="smoke-1", repo=smoke, usd=Decimal("0.02"))],
            10_000,
        )  # fmt: skip
    seen = api.get("/v1/costs", params={**SPAN, "group_by": "repo"}, headers=OPERATOR).json()
    assert smoke not in seen["choices"]["repo"] and "o/r" in seen["choices"]["repo"]
    assert smoke not in [s["key"] for s in seen["series"]]
    filtered = api.get("/v1/costs", params={**SPAN, "repo": "o/r"}, headers=OPERATOR).json()
    assert filtered["total"] > 0


def test_a_cost_no_person_named_is_the_sysadmins_for_a_system_health_goal_and_otherwise_muxxys(clean, monkeypatch):
    from fastapi import FastAPI

    monkeypatch.delenv(cloud_source.SETTING, raising=False)
    events = _events()
    events.add("attempt_finished", {"spent_usd": "0.30", "candidate": "x/claude:m"}, task_id="t-9")  # a smoke task
    events.add("attempt_finished", {"spent_usd": "0.40", "candidate": "x/claude:m"}, task_id="t-8")  # System health
    events.add("goal_titled", {"model": "claude:m", "usd_cost": "0.20"}, actor="planner")  # no goal
    tasks = {
        **TASKS,
        "t-9": {"id": "t-9", "title": "Deploy smoke task", "repo": "o/r", "task_type": "bug", "caller": "service"},
        "t-8": {"id": "t-8", "title": "Fix", "goal_id": "g-h", "repo": "o/r", "task_type": "bug", "caller": "planner"},
    }
    goals = {
        **GOALS,
        "g-h": {"id": "g-h", "created_by": "system", "title": "Health", "statement": "x", "repos": ["o/r"]},
    }
    with db.connect(autocommit=True) as conn:
        model_source.harvest(conn, events, tasks.get, goals.get)
    app = FastAPI()
    plain_words.install_scrubber(app)
    costs_api.register(app, lambda: "dave@example.com", Events(), Tasks(tasks), goals.get, lambda: FACTS)
    with TestClient(app) as client:
        found = client.get("/v1/costs", params={**SPAN, "source": "model", "group_by": "operator"}).json()
        assert {s["key"]: s["total"] for s in found["series"]} == {
            "dave@example.com": 3.26,
            "pat@example.com": 1.25,
            "muxxy": 0.5,
            "sysadmin": 0.4,
        }
        assert found["choices"]["operator"] == ["dave@example.com", "muxxy", "pat@example.com", "sysadmin"]
        assert found["labels"]["muxxy"] == "Muxxy" and found["labels"]["sysadmin"] == "Sysadmin"
        dave = client.get("/v1/costs", params={**SPAN, "source": "model", "operator": "dave@example.com"}).json()
        assert dave["total"] == 3.26, "a person's costs are their own work alone"
        picked = client.get("/v1/costs", params={**SPAN, "source": "model", "operator": "muxxy,sysadmin"}).json()
        assert picked["total"] == 0.9


def test_cost_per_active_user_divides_the_total_by_the_days_each_user_spent_on_a_goal(clean, monkeypatch):
    monkeypatch.delenv(cloud_source.SETTING, raising=False)

    def spend(day: int, operator: str, usd: str, goal: str = "g-1", source: str = "model") -> store.Cost:
        return store.Cost(
            day=date(2026, 12, day), source=source, item="task", usd=Decimal(usd), goal_id=goal, operator=operator
        )

    with db.connect(autocommit=True) as conn:
        store.add(
            conn,
            "model",
            [
                spend(1, "a@example.com", "5"),
                spend(2, "a@example.com", "5"),
                spend(2, "b@example.com", "5"),
                spend(2, "sysadmin", "5"),
                spend(2, "muxxy", "5"),
                spend(3, "", "5", goal=""),
            ],
            0,
        )
    app = FastAPI()
    plain_words.install_scrubber(app)
    costs_api.register(app, lambda: "dave@example.com", Events(), Tasks(TASKS), GOALS.get, lambda: {})
    span = {"from": "2026-12-01", "to": "2026-12-03"}
    with TestClient(app) as client:
        everyone = client.get("/v1/costs", params=span).json()
        assert everyone["total"] == 30.0
        assert (everyone["active_users"], everyone["user_days"], everyone["per_active_user"]) == (2, 3, 10.0)
        one = client.get("/v1/costs", params={**span, "operator": "b@example.com"}).json()
        assert (one["active_users"], one["user_days"], one["per_active_user"]) == (1, 1, 5.0)
        cloud = client.get("/v1/costs", params={**span, "source": "cloud"}).json()
        assert (cloud["active_users"], cloud["user_days"]) == (2, 3), "the category leaves the count alone"
        system = client.get("/v1/costs", params={**span, "operator": "sysadmin,muxxy"}).json()
        assert (system["active_users"], system["user_days"], system["per_active_user"]) == (0, 0, None)
        assert system["total"] == 15.0, "their cost, and the unnamed day's, stays in the total"
