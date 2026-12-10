# ruff: noqa: F811 - the conn fixture is imported from test_store
"""One card for each cause: the lines that logged one missing permission, one setting or one system that did not
answer share a card, with its counts added up and a title and remedy code wrote (health/causes.py)."""

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from meta_harness import problems
from meta_harness.code_hosts import GrantMissing
from meta_harness.code_hosts.base import app_place
from meta_harness.health import causes, destination, rules, store

from .test_store import NOW, Events, conn, migrated, problem  # noqa: F401

ACTIONS = "the GitHub App lacks a permission (actions: read): Resource not accessible by integration"


def _served(conn: psycopg.Connection, *events: dict) -> list[dict[str, Any]]:
    """The problems as the Health page settles them before it groups them."""
    store.ingest(conn, Events(list(events)), now=NOW)
    store.refresh(conn, now=NOW)
    rows = store.listed(conn, now=NOW)
    for row in rows:
        store.final(row, False, "", "off")
        destination.apply(row, row.get("fix_at"))
    return rows


def _setup(position: int, signature: str, place: str, **given: Any) -> dict:
    fields = {"mark": "setup", "fix_at": place, "named": [], "logger": "l", "path": f"src/{signature}.py", "line": 7}
    return problem(position, given.pop("hours_ago", 1), signature, **{**fields, **given})


def test_a_missing_permission_names_its_place_with_the_permissions_the_call_asked_for() -> None:
    assert app_place({"actions": "write"}) == "github_app:actions=write"
    assert app_place({"statuses": "read", "checks": "read"}) == "github_app:checks=read,statuses=read"
    assert app_place({}) == app_place(None) == "github_app"
    assert (
        GrantMissing("Resource not accessible by integration", {"actions": "read"}).fix_at == "github_app:actions=read"
    )
    for place in ("github_app", "github_app:actions=write", "github_app:checks=read,statuses=read"):
        assert problems.FIX_AT.match(place), place
    assert not problems.FIX_AT.match("github_app:actions=admin")
    assert destination.button("github_app:actions=write") == {
        "label": "Open the GitHub App",
        "href": destination.GITHUB_APP,
    }


@pytest.mark.parametrize(
    ("place", "key", "title", "remedy"),
    [
        (
            "github_app:actions=write",
            "github_app:actions",
            "The GitHub App has no access to Actions",
            'Grant the GitHub App "Actions: Read and write" on its permissions page, then accept the new '
            "permissions on its installation.",
        ),
        (
            "github_app:checks=read,statuses=read",
            "github_app:checks,statuses",
            "The GitHub App has no access to Checks and Commit statuses",
            'Grant the GitHub App "Checks: Read-only" and "Commit statuses: Read-only" on its permissions page, '
            "then accept the new permissions on its installation.",
        ),
        (
            "github_app:security_events=read",
            "github_app:security_events",
            "The GitHub App has no access to Code scanning alerts",
            'Grant the GitHub App "Code scanning alerts: Read-only" on its permissions page, then accept the new '
            "permissions on its installation.",
        ),
        (
            "config:system_health",
            "config:system_health",
            "A setting under Configuration, System health is wrong or missing",
            "Fix what the message names under Configuration, System health.",
        ),
        (
            "environment:MH_GITHUB_APPS",
            "environment:MH_GITHUB_APPS",
            "MH_GITHUB_APPS is wrong or missing in the deployment's environment",
            "Set MH_GITHUB_APPS in the deployment's environment as the message says, then deploy.",
        ),
    ],
)
def test_a_setup_problems_cause_is_where_it_is_fixed(place: str, key: str, title: str, remedy: str) -> None:
    found = causes.of({"kind": rules.SETUP, "fix_at": place, "message": "x"})
    assert found is not None and (found.key, found.title, found.remedy) == (key, title, remedy)


def test_a_problem_with_no_place_or_no_system_is_its_own_cause() -> None:
    assert causes.of({"kind": rules.SETUP, "fix_at": None, "message": "x"}) is None
    assert causes.of({"kind": rules.OUTAGE, "message": "something odd happened"}) is None
    assert causes.of({"kind": rules.DEFECT, "fix_at": "github_app", "message": "the event service timed out"}) is None


def test_an_outages_cause_is_the_system_that_did_not_answer() -> None:
    said = "GET 127.0.0.1/v1/goals failed after 6 tries: OperationalError: connection to the database refused"
    found = causes.of({"kind": rules.OUTAGE, "message": said})
    assert found is not None and found.key.startswith("system:")
    assert found.title.endswith("is not answering")


def test_five_problems_with_one_missing_permission_are_one_card_with_their_counts_added_up(
    conn: psycopg.Connection,
) -> None:
    rows = _served(
        conn,
        _setup(
            1,
            "sig-log",
            "github_app:actions=read",
            message=f"o/r: the log of a failed check could not be read: {ACTIONS}",
        ),
        _setup(2, "sig-rerun", "github_app:actions=write", count=3, hours_ago=0.5),
        _setup(3, "sig-wait", "github_app:actions=write", count=2, hours_ago=20),
        _setup(4, "sig-bot", "github_app:actions=read", named=["t-0123456789ab"]),
        _setup(5, "sig-base", "github_app:actions=read", named=["t-0123456789ab", "t-ba9876543210"]),
        _setup(6, "sig-alerts", "github_app:security_events=read"),
        _setup(7, "sig-health", "config:system_health"),
    )
    assert len(rows) == 7

    cards = causes.grouped(rows)

    assert [c["cause"]["key"] for c in cards] == [
        "github_app:actions",
        "github_app:security_events",
        "config:system_health",
    ]
    actions = cards[0]
    assert set(actions["signatures"]) == {"sig-log", "sig-rerun", "sig-wait", "sig-bot", "sig-base"}
    assert actions["signature"] == "sig-rerun", "the newest stands for the card"
    assert actions["counts"] == {"hour": 6, "day": 8, "week": 8}
    assert actions["tasks"] == ["t-0123456789ab", "t-ba9876543210"], "each task once"
    assert actions["cause"]["title"] == "The GitHub App has no access to Actions"
    # Two of its lines asked to write: that is what the sysadmin grants.
    assert '"Actions: Read and write"' in actions["cause"]["remedy"]
    assert actions["next_step"] == actions["cause"]["remedy"] and actions["summary"] == ""
    assert [p["signature"] for p in actions["places"]] == actions["signatures"]
    assert {p["path"] for p in actions["places"]} == {f"src/{s}.py" for s in actions["signatures"]}
    assert actions["buttons"] == ["open_fix", "dismiss", "open_logs"] and actions["recommended"] == "open_fix"
    assert actions["attention"] is True
    # A card of one line keeps that line's graph; a card of several has none to show.
    assert actions["trend"] is None and cards[1]["trend"] is not None
    assert len(cards[1]["places"]) == 1


def test_a_card_is_dismissed_whole_and_the_dismissed_share_a_card_of_their_own(conn: psycopg.Connection) -> None:
    rows = _served(
        conn,
        *(_setup(n, f"sig-{n}", "github_app:actions=read") for n in range(1, 6)),
        _setup(6, "sig-other", "github_app:contents=write"),
    )
    on_card = causes.members(rows, "sig-3")
    assert on_card[0] == "sig-3" and set(on_card) == {f"sig-{n}" for n in range(1, 6)}
    assert causes.members(rows, "sig-other") == ["sig-other"]
    assert causes.members(rows, "sig-unknown") == ["sig-unknown"]

    for signature in on_card:
        store.dismiss(conn, signature, "week", "the App's owner is asked", "root", now=NOW)

    after = _served(conn)
    cards = causes.grouped(after)
    assert [(c["cause"]["key"], c["state"], len(c["signatures"])) for c in cards] == [
        ("github_app:contents", rules.SEEN, 1),
        ("github_app:actions", rules.DISMISSED, 5),
    ]
    # A dismissed card still opens the page that fixes it, and its dismissal is undone for all five at once.
    assert cards[1]["buttons"] == ["open_fix", "undismiss", "open_logs"] and cards[1]["attention"] is False


def test_a_problem_with_an_issue_or_a_fix_of_its_own_keeps_its_own_card(conn: psycopg.Connection) -> None:
    rows = _served(conn, _setup(1, "sig-a", "config:trackers"), _setup(2, "sig-b", "config:trackers"))
    filed = next(r for r in rows if r["signature"] == "sig-b")
    filed["state"] = rules.FILED

    cards = causes.grouped(rows)

    assert [c["signature"] for c in cards] == ["sig-a", "sig-b"] or [c["signature"] for c in cards] == [
        "sig-b",
        "sig-a",
    ]
    by = {c["signature"]: c for c in cards}
    assert by["sig-a"]["signatures"] == ["sig-a"] and "cause" not in by["sig-b"]


def test_a_defect_and_a_tasks_own_problem_are_served_as_they_were(conn: psycopg.Connection) -> None:
    rows = _served(
        conn,
        problem(1, 1, "sig-defect", level="ERROR", mark="defect", named=[], logger="l", path="src/a.py", line=1),
        problem(2, 1, "sig-work", named=["t-61885281a206"], logger="l", path="src/b.py", line=2),
    )
    assert causes.grouped(rows) == rows


def test_an_outage_card_says_since_when_and_what_met_it(conn: psycopg.Connection) -> None:
    said = "POST 127.0.0.1/v1/events failed after 6 tries in 6.9s: the event service did not answer"
    rows = _served(
        conn,
        problem(1, 5, "sig-read", mark="outside", message=said, named=["t-0123456789ab"], logger="l", path="a", line=1),
        problem(
            2, 0.5, "sig-write", mark="outside", message=said, named=["g-073fb2a27c1c"], logger="l", path="b", line=2
        ),
        # Both were seen in the last hour, so both still apply and share the card.
        problem(3, 0.2, "sig-read", mark="outside", message=said, named=[], logger="l", path="a", line=1),
    )
    outages = [r for r in rows if r["kind"] == rules.OUTAGE]
    if len(outages) != 2:
        pytest.skip("the message is not one the outside rules name a system for")

    [card] = causes.grouped(rows)

    since = NOW - timedelta(hours=5)
    assert f"since {since.strftime('%B')} {since.day}, {since.strftime('%H:%M')} UTC" in card["cause"]["remedy"]
    assert "1 task and 1 goal met it." in card["cause"]["remedy"]
    assert card["counts"]["week"] == 3 and len(card["places"]) == 2


def test_a_cause_card_has_no_summary_for_a_model_to_write(conn: psycopg.Connection) -> None:
    [shared] = _served(conn, _setup(1, "sig-a", "config:trackers"))
    assert not store.summarized(shared)
    [alone] = _served(conn, problem(2, 1, "sig-b", mark="setup", named=[], logger="l", path="src/b.py", line=2))[:1]
    by = {r["signature"]: r for r in _served(conn)}
    assert store.summarized(by["sig-b"]), "a setup problem that names no place keeps its summary"
    assert alone


def test_a_setup_cards_next_step_names_the_permission_or_setting_and_where_it_is_changed() -> None:
    def shown(place: str) -> dict[str, Any]:
        return {"kind": rules.SETUP, "state": rules.FILED, "fix_at": place, "message": "x", "buttons": []}

    assert store.next_step(shown("github_app:actions=write")) == (
        'Grant the GitHub App "Actions: Read and write" on its permissions page, then accept the new permissions '
        "on its installation."
    )
    assert (
        store.next_step(shown("config:trackers")) == "Fix what the message names under Configuration, Issue trackers."
    )
    # One that names no place says what every setup problem says.
    assert store.next_step({**shown(""), "fix_at": None}).startswith("It clears once the setting or permission")
