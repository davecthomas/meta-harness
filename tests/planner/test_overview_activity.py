"""The Overview reads history once per request, under the reader's permissions."""

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient

from meta_harness.events import pages, types
from meta_harness.planner import overview_activity as feed
from meta_harness.supervisor import failures

NOW = datetime(2026, 12, 31, 0, 3, tzinfo=UTC)
URL = "https://github.com/acme/shop/pull/41"
REF = "github:acme/shop#8"
INTERNAL = "mh:i-0123456789ab"
GOAL = {"kind": "goal", "id": "g", "label": "Fix checkout"}
TASK = {"kind": "task", "id": "t", "label": "Check totals"}
ISSUE = {"kind": "issue", "id": REF, "label": "acme/shop#8", "goal_id": "g"}
PR = {"kind": "pr", "id": URL, "label": "PR acme/shop#41"}


def event(position: int, kind: str, at: datetime = NOW, task: str | None = None, **payload: Any) -> dict:
    return {
        "event_id": f"e{position}",
        "position": position,
        "event_type": kind,
        "time_utc": at.isoformat(),
        "task_id": task,
        "payload": payload,
    }


@pytest.fixture
def records(monkeypatch: pytest.MonkeyPatch) -> feed.Records:
    rows = feed.Records(
        goals={"g": {"id": "g", "statement": "Fix\ncheckout", "watch": {"stopped_at": None}}},
        tasks={
            "t": {
                "id": "t",
                "goal_id": "g",
                "name": "Check totals",
                "title": "A longer title",
                "external_ref": REF,
                "pr_url": "https://github.com/acme/shop/pull/63",
                "status": "closed",
            }
        },
        issues={
            REF: {"ref": REF, "goal_id": "g", "task_id": "t"},
            INTERNAL: {"ref": INTERNAL, "goal_id": "g"},
            "jira:VL-2": {"ref": "jira:VL-2", "goal_id": "g"},
        },
    )
    monkeypatch.setattr(feed, "_records", Mock(return_value=rows))
    return rows


def test_a_merge_names_only_what_merged_and_links_all_four_records(monkeypatch: pytest.MonkeyPatch) -> None:
    session = MagicMock()
    conn = session.return_value.__enter__.return_value
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchall.side_effect = [
        [{"ref": REF, "goal_id": "g", "task_id": "t"}],
        [{"id": "g", "title": "Fix checkout"}],
    ]
    tasks = Mock(return_value=([{"id": "t", "goal_id": "g", "external_ref": REF, "title": "Check totals"}], 1))
    monkeypatch.setattr(feed.db, "session", session)
    monkeypatch.setattr(feed.task_store, "list_tasks", tasks)
    reader = Mock()
    reader.read.return_value = {
        "events": [event(1, "issue_added", goal_id="g", ref=REF), event(2, "pull_request_merged", task="t", pr_url=URL)]
    }
    merge, pickup = feed.activity(reader, 20, NOW)["items"]
    assert merge == {
        "id": "e2",
        "at": NOW.isoformat(),
        "action": "merged",
        "line": [PR, " merged."],
        "context": [TASK, " · ", ISSUE, " · ", GOAL],
    }
    assert pickup["line"] == ["Muxxy picked up ", ISSUE, "."]
    assert pickup["action"] == "issue_added"
    assert pickup["context"] == [TASK, " · ", GOAL]
    session.assert_called_once_with()
    tasks.assert_called_once_with(conn, None, None, None, 1, ids=["t"])
    assert cursor.execute.call_count == 2


def test_show_earlier_orders_by_time_across_pages_and_keeps_each_event_once(
    records: feed.Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pages, "PAGE", 2)
    cutoff = NOW - timedelta(hours=24)
    newest = event(1, "goal_met", NOW - timedelta(minutes=1), goal_id="g")
    reader = Mock()
    reader.read.side_effect = [
        {"events": [newest, event(2, "goal_watch_set", cutoff, goal_id="g", on=False)]},
        {"events": [newest, event(3, "goal_watch_set", NOW - timedelta(minutes=5), goal_id="g", on=True)]},
        {"events": [event(4, "goal_created", cutoff - timedelta(microseconds=1), goal_id="g")]},
    ]
    answer = feed.activity(reader, 3, NOW)
    assert [item["id"] for item in answer["items"]] == ["e1", "e3", "e2"]
    assert [item["action"] for item in answer["items"]] == ["goal_met", "watch", "watch_stopped"]
    assert not answer["more"]
    assert answer["items"][0]["line"] == ["Goal met: ", GOAL, "."]
    assert answer["items"][1]["line"] == ["Muxxy resumed watching for new issues in ", GOAL, "."]
    assert answer["items"][2]["line"] == ["Muxxy stopped watching for new issues in ", GOAL, "."]
    assert reader.read.call_args.kwargs["since"] == cutoff.isoformat()
    assert reader.read.call_args.args == (3, 2)


def test_grouped_issues_keep_separate_tracker_and_internal_links(records: feed.Records) -> None:
    reader = Mock()
    reader.read.return_value = {
        "events": [
            event(1, "plan_approved", goal_id="g", issues=["VL-2", INTERNAL, REF]),
            event(2, "issue_split", goal_id="g", ref=REF, issues=["jira:VL-2", INTERNAL]),
        ]
    }
    split, approved = feed.activity(reader, 20, NOW)["items"]
    jira = {"kind": "issue", "id": "jira:VL-2", "goal_id": "g", "label": "VL-2"}
    own = {"kind": "issue", "id": INTERNAL, "goal_id": "g", "label": "i-0123456789ab"}
    assert split["line"] == ["Muxxy split ", ISSUE, " into ", jira, ", ", own, "."]
    pull = {"kind": "pr", "id": "https://github.com/acme/shop/pull/63", "label": "PR acme/shop#63"}
    assert approved["context"] == [jira, " · ", own, " · ", ISSUE, " · ", TASK, " · ", pull]


def test_a_watch_picks_up_an_issue_before_it_gets_a_task(records: feed.Records) -> None:
    reader = Mock()
    reader.read.return_value = {
        "events": [
            event(1, "goal_created", goal_id="g", start=True),
            event(2, "issue_added", goal_id="g", ref=REF),
            event(3, "issue_joined", task="t", goal_id="g", ref=REF),
        ]
    }
    joined, picked_up, watch = feed.activity(reader, 20, NOW)["items"]
    assert watch["line"] == ["Muxxy started watching for new issues in ", GOAL, "."]
    assert picked_up["line"] == ["Muxxy picked up ", ISSUE, "."]
    assert joined["line"] == ["Muxxy linked ", ISSUE, " to ", TASK, "."]


def test_an_issues_hold_its_release_and_what_muxxy_does_about_a_stuck_one_are_listed(records: feed.Records) -> None:
    """On 2026-12-31 the feed said that Muxxy picked up two issues, and nothing of what then held them."""
    about = {"goal_id": "g", "ref": REF}
    held = {"held_reason": "Muxxy could not split it: busy. It tries again at 10:20 UTC", "held_kind": "size"}
    reader = Mock()
    reader.read.return_value = {
        "events": [
            event(1, "issue_held", **about, **held),
            event(2, "issue_released", **about),
            event(3, "issue_stuck", **about, cause="Muxxy did not start a planning run for it."),
            event(4, "issue_planned_again", **about, started=False),
            event(5, "issue_planned_again", **about, started=True),
            event(6, "issue_unstuck", **about),
        ]
    }

    items = feed.activity(reader, 20, NOW)["items"][::-1]

    assert [item["line"] for item in items] == [
        [ISSUE, " is on hold: This issue is too large for one pull request, and Muxxy didn't split it."],
        [ISSUE, " is no longer on hold."],
        [ISSUE, " is stuck: Muxxy did not start a planning run for it."],
        ["Muxxy tried to plan ", ISSUE, " again, but no planning run started."],
        ["Muxxy is planning ", ISSUE, " again."],
        [ISSUE, " is no longer stuck."],
    ]
    assert items[0]["context"][-1] == GOAL and items[0]["action"] == "issue_held"


def test_a_hold_for_a_plan_is_said_as_its_goal_plans_it(records: feed.Records) -> None:
    """A goal that takes in its issues plans the new one itself, so nobody is told to press Plan again."""
    held = event(1, "issue_held", goal_id="g", ref=REF, held_reason="it joined after the plan", held_kind="after_plan")
    reader = Mock()
    reader.read.return_value = {"events": [held]}

    [plans] = feed.activity(reader, 20, NOW)["items"]
    records.goals["g"]["watch"] = None
    [asks] = feed.activity(reader, 20, NOW)["items"]

    assert plans["line"] == [ISSUE, " is on hold: Muxxy is planning this issue."]
    assert asks["line"] == [ISSUE, " is on hold: This issue joined the goal after its plan was approved."]


def test_a_hold_only_an_earlier_release_recorded_still_reads_as_its_sentence(records: feed.Records) -> None:
    """No issue is held as `gaps` now, so the event is the only record that names the kind."""
    assert "gaps" not in failures.HOLDS
    reader = Mock()
    reader.read.return_value = {"events": [event(1, "issue_held", goal_id="g", ref=REF, held_kind="gaps")]}

    [held] = feed.activity(reader, 20, NOW)["items"]

    assert held["line"] == [ISSUE, " is on hold: Muxxy could not get this issue ready to run yet."]


def test_the_hold_of_a_split_issue_is_left_to_the_line_of_its_split(records: feed.Records) -> None:
    reader = Mock()
    reader.read.return_value = {
        "events": [event(1, "issue_held", goal_id="g", ref=REF, held_reason="it was split", held_kind="split")]
    }
    assert feed.activity(reader, 20, NOW)["items"] == []


def test_history_keeps_the_approval_request_after_approval_and_uses_the_recorded_pr(records: feed.Records) -> None:
    reader = Mock()
    reader.read.return_value = {
        "events": [event(1, "approval_waits", task="t", pr_url=URL), event(2, "approval_given", task="t", pr_url=URL)]
    }
    approved, asked = feed.activity(reader, 20, NOW)["items"]
    assert approved["line"] == ["Task ", TASK, " got approval."]
    assert asked["line"] == ["Task ", TASK, " needed approval."]
    assert asked["context"] == approved["context"] == [ISSUE, " · ", PR, " · ", GOAL]


def test_starts_and_stops_exclude_unchanged_status_checks_and_model_calls(records: feed.Records) -> None:
    reader = Mock()
    reader.read.return_value = {
        "events": [
            event(1, "task_status_changed", task="t", **{"from": "queued", "to": "running"}),
            event(2, "task_status_changed", task="t", **{"from": "running", "to": "running"}),
            event(3, "pull_request_checks", task="t"),
            event(4, "model_call", task="t"),
            event(5, "task_status_changed", task="t", **{"from": "running", "to": "failed"}),
        ]
    }
    stopped, started = feed.activity(reader, 20, NOW)["items"]
    assert (started["action"], stopped["action"]) == ("run", "failed")
    assert started["line"] == ["Task ", TASK, " started."]
    assert stopped["line"] == ["Task ", TASK, " failed."]
    requested = set(reader.read.call_args.kwargs["event_type"].split(","))
    assert requested.isdisjoint({"model_call", "pull_request_checks", "task_stopped", "pull_request_opened"})
    assert requested <= set(types.naming("task", "goal", "issue"))


def test_recovery_does_not_turn_an_old_pr_or_a_repeat_publication_into_a_new_open(records: feed.Records) -> None:
    reader = Mock()
    earlier = NOW - timedelta(hours=1)
    old = NOW - timedelta(hours=25)
    reader.read.return_value = {
        "events": [
            event(1, "pull_request_closed", task="t", pr_url=URL),
            event(2, "pull_request_opened", task="t", pr_url=URL),
            event(3, "pull_request_created", task="t", pr_url=URL, created_at=earlier.isoformat()),
            event(
                4,
                "pull_request_created",
                task="t",
                pr_url="https://github.com/acme/shop/pull/2",
                created_at=old.isoformat(),
            ),
            event(
                5,
                "pull_request_merged",
                task="t",
                pr_url="https://github.com/acme/shop/pull/3",
                merged_at=old.isoformat(),
            ),
        ]
    }
    closed, opened = feed.activity(reader, 20, NOW)["items"]
    assert closed["line"] == [PR, " closed without merging."]
    assert opened["line"] == [PR, " opened."]
    assert opened["at"] == earlier.isoformat()


def test_unreadable_or_missing_subjects_never_count_toward_the_limit_or_more(records: feed.Records) -> None:
    records.issues[REF]["goal_id"] = "another"
    reader = Mock()
    reader.read.return_value = {
        "events": [
            event(1, "goal_met", goal_id="private"),
            event(2, "pull_request_merged", task="t", pr_url=URL),
            event(3, "pull_request_closed", task="t", pr_url="not a destination"),
            event(4, "issue_added", goal_id="g", ref=REF),
            event(5, "pull_request_merged", task="hidden", pr_url=URL),
            event(6, "issue_joined", task="t", goal_id="private", ref=REF),
        ]
    }
    answer = feed.activity(reader, 1, NOW)
    assert not answer["more"]
    [merge] = answer["items"]
    assert merge["id"] == "e2"
    assert merge["context"] == [TASK, " · ", GOAL]


def test_route_requires_operator_and_serves_increasing_prefixes_up_to_5000(records: feed.Records) -> None:
    app, reader = FastAPI(), Mock()
    now = datetime.now(UTC)
    reader.read.return_value = {"events": [event(i, "goal_met", now, goal_id="g") for i in range(1, 22)]}

    def operator(authorization: str = Header()) -> str:
        return authorization

    feed.register(app, operator, reader)
    path = "/v1/overview/activity"
    with TestClient(app) as client:
        assert client.get(path).status_code == 422
        reader.read.assert_not_called()
        client.headers["Authorization"] = "Bearer operator"
        first = client.get(path).json()
        earlier = client.get(path, params={"limit": 5000}).json()
        assert len(first["items"]) == 10 and first["more"]
        assert len(earlier["items"]) == 21 and not earlier["more"]
        assert earlier["items"][:10] == first["items"]
        assert first["items"][0]["id"] == "e21" and first["items"][-1]["id"] == "e12"
        assert client.get(path, params={"limit": 0}).status_code == 422
        assert client.get(path, params={"limit": 5001}).status_code == 422


class Log:
    """An event service that holds these events and, like the real one, answers with the last ones before a position."""

    def __init__(self, *events: dict) -> None:
        self.events, self.read_before = events, []

    def read(self, from_position: int = 0, limit: int = 500, before_position: int = 2**62, **filters: str) -> dict:
        self.read_before.append(before_position)
        assert filters == {"event_type": ",".join(feed.EVENT_TYPES)}
        return {"events": [e for e in self.events if from_position < e["position"] < before_position][-limit:]}


def _ids(answer: dict) -> list[str]:
    return [item["id"] for item in answer["items"]]


def test_the_latest_entry_is_given_however_old_it_is_and_the_last_day_leaves_it_out(records: feed.Records) -> None:
    old = event(1, "goal_met", NOW - timedelta(days=40), goal_id="g")
    log = Log(old)
    assert feed.latest(log, 3, now=NOW) == {
        "items": [
            {"id": "e1", "at": old["time_utc"], "action": "goal_met", "line": ["Goal met: ", GOAL, "."], "context": []}
        ],
        "more": False,
    }
    assert len(log.read_before) == 1, "every event was on the first page"
    assert feed.latest(Log(), 3, now=NOW) == {"items": [], "more": False}
    reader = Mock()
    reader.read.return_value = {"events": [old]}
    assert feed.activity(reader, 3, NOW) == {"items": [], "more": False}


def test_the_latest_stop_at_the_limit_newest_first_and_answer_as_the_last_day_does(records: feed.Records) -> None:
    hours = [event(n, "goal_met", NOW - timedelta(hours=5 - n), goal_id="g") for n in range(1, 5)]
    ahead = event(5, "goal_met", NOW + timedelta(hours=1), goal_id="g")
    log, reader = Log(*hours, ahead), Mock()
    reader.read.return_value = {"events": [*hours, ahead]}
    assert _ids(feed.latest(log, 3, now=NOW)) == ["e4", "e3", "e2"]
    for limit in (3, 4, 5):
        assert feed.latest(log, limit, now=NOW) == feed.activity(reader, limit, NOW), limit


def test_the_latest_are_read_a_page_back_at_a_time_until_there_are_enough(
    records: feed.Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(feed, "PAGE_BACK", 2)
    days = [event(n, "goal_met", NOW - timedelta(days=10 - n), goal_id="g") for n in range(1, 8)]
    # Nothing of these two can be said, so the newest page gives no entry.
    hidden = [event(n, "goal_met", NOW, goal_id="private") for n in (8, 9)]
    log = Log(*days, *hidden)
    found = feed.latest(log, 2, now=NOW)
    assert _ids(found) == ["e7", "e6"] and found["more"]
    assert log.read_before == [feed.LAST, 8, 6], "one page more than the two entries proves there are earlier ones"


def test_the_latest_hold_an_older_event_that_happened_after_one_recorded_late(
    records: feed.Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sweep that finds a merge of last month records it today, after what happened yesterday."""
    monkeypatch.setattr(feed, "PAGE_BACK", 2)
    month_ago = (NOW - timedelta(days=30)).isoformat()
    log = Log(
        event(1, "goal_met", NOW - timedelta(days=2), goal_id="g"),
        event(2, "goal_met", NOW - timedelta(days=1), goal_id="g"),
        event(3, "pull_request_merged", task="t", pr_url=URL, merged_at=month_ago),
        event(4, "pull_request_merged", task="t", pr_url=URL, merged_at=month_ago),
    )
    assert _ids(feed.latest(log, 1, now=NOW)) == ["e2"]


def test_the_latest_read_no_further_back_than_their_bound(
    records: feed.Records, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Events that give no entry never make one question read the whole log, and the answer says some are left."""
    monkeypatch.setattr(feed, "PAGE_BACK", 2)
    monkeypatch.setattr(feed, "PAGES_BACK", 3)
    log = Log(*(event(n, "goal_met", goal_id="private") for n in range(1, 21)))
    assert feed.latest(log, 1, now=NOW) == {"items": [], "more": True}
    assert log.read_before == [feed.LAST, 19, 17]
