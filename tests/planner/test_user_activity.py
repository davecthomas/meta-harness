"""The sysadmin's User activity tab: each user's figures per bucket, and System's, with no work named
(planner/user_activity.py)."""

import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from meta_harness.planner import goal_types, user_activity

from .test_activity import Reader

# The tab reads the planner's answer: the console's types and its source are checked against this module.
pytestmark = pytest.mark.console_source
ROOT = Path(__file__).resolve().parents[2]
ADMIN = ROOT / "console" / "src" / "features" / "admin"

NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
ANA, BO, CY, STRANGER = "ana@example.com", "bo@example.com", "cy@example.com", "op@example.com"


def at(text: str) -> datetime:
    return datetime.fromisoformat(text)


def events(*found: tuple[str | None, str, str, dict]) -> Reader:
    """A reader holding each (task, type, time, payload), in that order."""
    reader = Reader(*[(task_id or "", kind, 0, payload) for task_id, kind, _, payload in found])
    for event, (_, _, when, _) in zip(reader.events, found, strict=True):
        event["time_utc"] = when
    return reader


def goal(goal_id: str, who: str, started: str | None, kind: str = "issues") -> dict:
    return {"id": goal_id, "who": who, "started_at": at(started) if started else None, "goal_type": kind}


def task(task_id: str, who: str, created: str) -> dict:
    return {"id": task_id, "who": who, "created_at": at(created)}


def cost(who: str, day: str, usd: str) -> dict:
    return {"who": who, "day": date.fromisoformat(day), "usd": Decimal(usd)}


ROWS = user_activity.Rows(
    people={ANA, BO, CY},
    goals=[
        goal("g-ana-doc", ANA, "2026-11-28T10:00:00+00:00", "spec"),
        goal("g-ana-saved", ANA, None),
        goal("g-bo", BO, "2026-11-30T09:00:00+00:00"),
        goal("g-muxxy", "system", "2026-11-29T10:00:00+00:00", "self_healing"),
        goal("g-stranger", STRANGER, "2026-11-29T10:00:00+00:00"),
    ],
    tasks=[
        task("t-ana", ANA, "2026-11-28T11:00:00+00:00"),
        task("t-bo", BO, "2026-11-30T10:00:00+00:00"),
        task("t-muxxy", "system", "2026-11-29T11:00:00+00:00"),
        task("t-stranger", STRANGER, "2026-11-29T11:00:00+00:00"),
    ],
    spend=[
        cost(ANA, "2026-11-28", "2.5"),
        cost(ANA, "2026-11-30", "1.25"),
        cost("system", "2026-11-29", "0.75"),
        cost(STRANGER, "2026-11-29", "9"),
    ],
)
READER = events(
    ("t-ana", "pull_request_merged", "2026-11-30T10:00:00+00:00", {"merged_at": "2026-11-29T10:00:00Z"}),
    ("t-muxxy", "pull_request_merged", "2026-11-30T10:00:00+00:00", {}),
    ("t-stranger", "pull_request_merged", "2026-11-30T10:00:00+00:00", {}),
    ("t-bo", "pull_request_closed", "2026-11-30T11:00:00+00:00", {}),
    (None, "goal_met", "2026-11-30T08:00:00+00:00", {"goal_id": "g-ana-doc"}),
    (None, "document_review_finished", "2026-11-28T12:00:00+00:00", {"goal_id": "g-ana-doc", "state": "done"}),
    (None, "document_review_finished", "2026-11-29T12:00:00+00:00", {"goal_id": "g-ana-doc", "state": "failed"}),
    (None, "document_review_finished", "2026-11-30T11:00:00+00:00", {"goal_id": "g-ana-doc", "state": "partial"}),
    (None, "goal_met", "2026-11-29T08:00:00+00:00", {"goal_id": "g-stranger"}),
)


def test_each_user_has_each_figure_per_bucket_from_goals_tasks_merges_reviews_and_costs():
    found = user_activity.answer(ROWS, READER, NOW)

    assert (found["bucket"], found["from"], found["to"]) == ("day", "2026-11-28", "2026-11-30")
    assert found["buckets"] == ["2026-11-28", "2026-11-29", "2026-11-30"]
    assert [u["user"] for u in found["users"]] == [ANA, BO, "system"], "by email, System last, no one with nothing"
    ana, bo, muxxy = found["users"]
    assert ana["values"] == {
        "merged": [0, 1, 0],
        "created_prs": [0, 0, 0],
        "goals_started": [1, 0, 0],
        # A review that failed read nothing; one that ended early read what it could.
        "documents_reviewed": [1, 0, 1],
        "goals_met": [0, 0, 1],
        "tasks_run": [1, 0, 0],
        "spend": [2.5, 0, 1.25],
        "active_users": [1, 1, 1],
    }
    assert ana["by_type"] == {"goals_started": {"spec": [1, 0, 0]}}
    assert bo["values"]["goals_started"] == bo["values"]["tasks_run"] == [0, 0, 1]
    assert bo["values"]["merged"] == [0, 0, 0], "a pull request closed without merging is no merge"
    assert bo["values"]["active_users"] == [0, 0, 1]
    assert bo["by_type"] == {"goals_started": {"issues": [0, 0, 1]}}


def test_system_counts_muxxys_own_goals_and_no_users_and_is_never_an_active_user():
    muxxy = user_activity.answer(ROWS, READER, NOW)["users"][-1]

    assert muxxy["user"] == "system"
    assert muxxy["values"] == {
        "merged": [0, 0, 1],
        "created_prs": [0, 0, 0],
        "goals_started": [0, 1, 0],
        "documents_reviewed": [0, 0, 0],
        "goals_met": [0, 0, 0],
        "tasks_run": [0, 1, 0],
        "spend": [0, 0.75, 0],
        "active_users": [0, 0, 0],
    }
    assert muxxy["by_type"] == {"goals_started": {"self_healing": [0, 1, 0]}}


def test_the_answer_names_users_and_counts_and_no_goal_task_or_document():
    text = json.dumps(user_activity.answer(ROWS, READER, NOW))

    for name in ("g-ana-doc", "g-ana-saved", "g-bo", "g-muxxy", "t-ana", "t-bo", "t-muxxy", STRANGER):
        assert name not in text
    found = json.loads(text)
    assert set(found) == {"bucket", "from", "to", "buckets", "figures", "goal_types", "users"}
    assert all(set(u) == {"user", "values", "by_type"} for u in found["users"])


def test_the_figures_and_the_goal_types_come_with_their_names_in_the_order_the_tab_offers_them():
    found = user_activity.answer(ROWS, READER, NOW)

    assert found["figures"] == [
        {"key": "merged", "label": "Pull requests merged", "unit": "count", "by_type": False},
        {"key": "created_prs", "label": "Pull requests created", "unit": "count", "by_type": False},
        {"key": "goals_started", "label": "Goals started", "unit": "count", "by_type": True},
        {"key": "documents_reviewed", "label": "Documents reviewed", "unit": "count", "by_type": False},
        {"key": "goals_met", "label": "Goals met", "unit": "count", "by_type": False},
        {"key": "tasks_run", "label": "Tasks run", "unit": "count", "by_type": False},
        {"key": "spend", "label": "Spend", "unit": "usd", "by_type": False},
        {"key": "active_users", "label": "Active users", "unit": "users", "by_type": False},
    ]
    assert found["goal_types"] == [
        {"key": kind.name, "label": goal_types.served(kind)["label"]} for kind in goal_types.TYPES
    ]
    assert all(set(u["values"]) == {f["key"] for f in found["figures"]} for u in found["users"])


def test_the_events_are_read_once_for_pulls_and_once_for_goals_of_only_the_types_counted():
    asked: list[dict] = []
    real = READER.read

    def recording(from_position: int = 0, limit: int = 500, before_position: int | None = None, **filters: str):
        asked.append(filters)
        return real(from_position, limit, before_position, **filters)

    reader = events()
    reader.read = recording  # type: ignore[method-assign]
    user_activity.answer(ROWS, reader, NOW)

    assert asked == [
        {"event_type": "pull_request_merged,pull_request_created"},
        {"event_type": "goal_met,document_review_finished"},
    ]


def test_the_chart_counts_a_creation_once_on_its_local_day_even_after_the_task_loses_the_pr() -> None:
    rows = user_activity.Rows({ANA}, [], [task("t-1", ANA, "2026-11-28T10:00:00+00:00")], [])
    recovered = "2026-11-30T11:00:00+00:00"
    fact = {"pr_url": "https://github.com/Acme/API/pull/1", "created_at": "2026-11-30T00:30:00Z"}
    reader = events(
        ("t-1", "pull_request_created", recovered, fact),
        ("t-1", "pull_request_created", recovered, {**fact, "pr_url": fact["pr_url"].lower()}),
        ("t-1", "pull_request_opened", recovered, {"pr_url": "https://github.com/Acme/API/pull/2"}),
    )
    values = user_activity.answer(rows, reader, NOW, "America/Chicago")["users"][0]["values"]
    assert values["created_prs"] == [0, 1, 0]
    assert values["active_users"] == [1, 1, 0]


def test_days_are_the_viewers_and_the_bucket_follows_the_span():
    # 00:30 UTC on the 30th is the evening of the 29th in Chicago.
    rows = user_activity.Rows({ANA}, [], [task("t-1", ANA, "2026-11-30T00:30:00+00:00")], [])
    found = user_activity.answer(rows, events(), NOW, "America/Chicago")
    assert (found["from"], found["buckets"]) == ("2026-11-29", ["2026-11-29", "2026-11-30"])
    assert found["users"][0]["values"]["tasks_run"] == [1, 0]

    long_ago = (NOW - timedelta(days=100)).isoformat()
    rows = user_activity.Rows({ANA}, [], [task("t-1", ANA, long_ago), task("t-2", ANA, NOW.isoformat())], [])
    found = user_activity.answer(rows, events(), NOW)
    assert found["bucket"] == "week" and len(found["buckets"]) == 16
    assert sum(found["users"][0]["values"]["tasks_run"]) == 2


@pytest.mark.parametrize("people", [set(), {ANA}])
def test_with_no_record_there_is_nothing_to_draw(people: set[str]):
    found = user_activity.answer(user_activity.Rows(people, [], [], []), events(), NOW)
    assert (found["buckets"], found["users"], found["from"], found["to"]) == ([], [], "2026-11-30", "2026-11-30")


def test_the_console_reads_each_figure_by_the_units_served_and_names_no_figure_itself():
    api = (ADMIN / "api.ts").read_text()
    declared = api[api.index("export interface ActivityFigure") :]
    units = re.search(r"unit: ([^;]+);", declared)
    assert units is not None
    assert set(re.findall(r'"(\w+)"', units.group(1))) == {user_activity.COUNT, user_activity.USD, user_activity.USERS}
    tab = (ADMIN / "UserActivity.tsx").read_text()
    named = [f.key for f in user_activity.FIGURES if f'"{f.key}"' in tab]
    assert not named, "the tab draws the figures the planner serves, by their units, and names none itself"
