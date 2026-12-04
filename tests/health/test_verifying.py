# ruff: noqa: F811 - the conn fixture is imported from test_store
"""A merged fix waits for the deploy that holds it, is verified after 24 quiet hours, and a problem that comes back
after the deploy reopens its issue and is filed again (health/verifying.py, VL-15206). The tracker, the code host
and the event service are fakes."""

import asyncio
from datetime import datetime, timedelta
from typing import Any

import pytest

from meta_harness import db
from meta_harness.health import rules, store, verifying
from meta_harness.planner import actions, repos
from meta_harness.run_service.code_host import CheckRun
from meta_harness.trackers.base import DONE, TODO, Issue, TrackerError

from .test_store import NOW, conn, migrated  # noqa: F401

pytestmark = pytest.mark.db

REPO = "o/muxxy"
SHA = "a" * 40
PR = f"https://github.com/{REPO}/pull/7"
REF = "jira:VL-100"


class Tracker:
    """The problem's issue: its comments and the statuses it was moved to."""

    def __init__(self, gone: bool = False, refuse: bool = False) -> None:
        self.comments: list[tuple[str, str]] = []
        self.moves: list[tuple[str, str]] = []
        self.gone, self.refuse = gone, refuse

    def named(self, scheme: str, why: str) -> "Tracker":
        return self

    async def comment(self, ref: str, body: str) -> str:
        if self.refuse:
            raise TrackerError("Jira refused the request (500): try later")
        if self.gone:
            raise TrackerError("Jira refused the request (404): Issue does not exist", retryable=False, status=404)
        self.comments.append((ref, str(body)))
        return ""

    async def set_status(self, ref: str, status: str) -> bool:
        if self.refuse:
            raise TrackerError("Jira refused the request (500): try later")
        if self.gone:
            raise TrackerError("Jira refused the request (404): Issue does not exist", retryable=False, status=404)
        self.moves.append((ref, status))
        return True

    async def read(self, ref: str) -> Issue:
        return Issue(ref, REPO, 100, "t", "b", [], "open")


class Host:
    """The code host: the default branch's newest commit, which holds the merge or not, and its checks."""

    def __init__(self, newest: str | None = None, runs: list[CheckRun] | None = None) -> None:
        self.newest, self.runs = newest, runs or []
        self.asked: list[tuple[str, str]] = []

    async def newest_containing(self, repo: str, base: str, sha: str) -> str | None:
        self.asked.append((repo, sha))
        return self.newest

    async def check_runs(self, repo: str, sha: str) -> list[CheckRun]:
        return self.runs


class Events:
    """The event service: the merge's checks as the run service recorded them, and what verification records."""

    def __init__(self, checks: list[dict[str, Any]] | None = None) -> None:
        self.stored = [
            {"position": n + 1, "event_type": "merge_checks", "task_id": "t-1", "time_utc": at.isoformat(),
             "payload": payload}
            for n, (payload, at) in enumerate((c["payload"], c["at"]) for c in checks or [])
        ]  # fmt: skip
        self.emitted: list[tuple[str, dict]] = []

    def read(self, from_position: int = 0, limit: int = 500, **filters: str) -> dict:
        types = filters["event_type"].split(",")
        found = [e for e in self.stored if e["event_type"] in types and e["task_id"] == filters.get("task_id")]
        return {"events": found}

    def emit(self, event_type: str, payload: dict | None = None, **fields: Any) -> str:
        self.emitted.append((event_type, payload or {}))
        return "e"


@pytest.fixture(autouse=True)
def no_check_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """A repo whose settings name no deploy check, unless a test names one."""
    monkeypatch.setattr(repos, "settings", lambda name: repos.Repo(name, "github", [], ""))


def _merged(conn, signature: str = "sig-a", merged_hours_ago: float = 30, **row: Any) -> str:
    conn.execute(
        "INSERT INTO planner.health_problem (signature, service, logger, level, message, kind, priority, state, "
        "first_seen, last_seen, issue_ref, fix_sha, fix_pr_url, fix_task_id, fix_repo, fix_merged_at, goal_ended_id, "
        "goal_ended_status) VALUES (%s, 'planner', 'meta_harness.planner', 'ERROR', 'the update failed', 'defect', "
        "'high', %s, %s, %s, %s, %s, %s, 't-1', %s, %s, 'g-000000000001', 'met')",
        (signature, rules.FIX_MERGED, NOW - timedelta(days=3), NOW - timedelta(hours=40), REF, SHA, PR, REPO,
         NOW - timedelta(hours=merged_hours_ago)),
    )  # fmt: skip
    for column, value in row.items():
        conn.execute(f"UPDATE planner.health_problem SET {column} = %s WHERE signature = %s", (value, signature))
    return signature


def _sighting(conn, at: datetime, count: int = 1, signature: str = "sig-a", position: int = 1) -> None:
    conn.execute(
        "INSERT INTO planner.health_sighting (signature, position, at, service, level, count) "
        "VALUES (%s, %s, %s, 'planner', 'ERROR', %s)",
        (signature, position, at, count),
    )


def _row(conn, signature: str = "sig-a") -> dict[str, Any]:
    return store.one(conn, signature, NOW)["row"]


def _advance(tracker: Tracker, events: Events, host: Host, now: datetime = NOW) -> None:
    asyncio.run(verifying.advance(tracker, events, host, now))


def test_a_merge_waits_for_its_deploy_check_to_pass_on_a_commit_that_holds_it(conn, monkeypatch) -> None:
    monkeypatch.setattr(repos, "settings", lambda name: repos.Repo(name, "github", [], "Deploy"))
    _merged(conn)
    tracker, events = Tracker(), Events()
    # The default branch does not hold the merge yet: it waits, and the row says for what.
    _advance(tracker, events, Host(newest=None))
    row = _row(conn)
    assert (row["state"], row["deployed_at"], row["deploy_check"]) == (rules.FIX_MERGED, None, "Deploy")
    assert row["deploy_note"] == "waits for Deploy to pass on a commit that holds the merge"
    # Its newest commit holds it, and the deploy there is still running: it waits.
    _advance(tracker, events, Host("b" * 40, [CheckRun("Deploy", "in_progress", None, "")]))
    assert _row(conn)["deployed_at"] is None
    # The deploy passed there: deployed now, and the 24 hours start.
    _advance(tracker, events, Host("b" * 40, [CheckRun("Deploy", "completed", "success", "")]))
    row = _row(conn)
    assert (row["state"], row["deployed_at"], row["deploy_note"]) == (rules.FIX_MERGED, NOW, None)
    assert store.one(conn, "sig-a", NOW)["fix"]["deployed_at"] == NOW.isoformat()


def test_the_merges_own_checks_say_when_the_deploy_passed(conn) -> None:
    _merged(conn)
    at = NOW - timedelta(hours=29)
    events = Events(
        [{"payload": {"merge_sha": SHA, "state": "passed", "deploy_check": "Deploy", "live": True}, "at": at}]
    )
    host = Host()
    _advance(Tracker(), events, host)
    assert (_row(conn)["deployed_at"], _row(conn)["deploy_check"]) == (at, "Deploy")
    assert host.asked == []


def test_with_no_deploy_check_the_merge_time_stands_and_the_row_says_so(conn) -> None:
    _merged(conn, merged_hours_ago=1)
    # The merge's checks have not said which one deploys yet.
    _advance(Tracker(), Events(), Host())
    assert _row(conn)["deployed_at"] is None
    assert _row(conn)["deploy_note"] == "waits for the merge's checks to say which one deploys"
    # They ended, and none deploys: the 24 hours count from the merge.
    events = Events([{"payload": {"merge_sha": SHA, "state": "passed"}, "at": NOW}])
    _advance(Tracker(), events, Host())
    row = _row(conn)
    assert row["deployed_at"] == NOW - timedelta(hours=1)
    assert "names no deploy check" in row["deploy_note"] and "Configuration, Repos" in row["deploy_note"]


def test_24_quiet_hours_after_the_deploy_verify_the_fix_and_close_the_issue(conn) -> None:
    deployed = NOW - timedelta(hours=23)
    _merged(conn, deployed_at=deployed, deploy_check="Deploy")
    # A sighting before the deploy is the old code's.
    _sighting(conn, deployed - timedelta(minutes=5))
    tracker, events = Tracker(), Events()
    _advance(tracker, events, Host())
    assert _row(conn)["state"] == rules.FIX_MERGED and tracker.comments == []
    _advance(tracker, events, Host(), NOW + timedelta(hours=1))
    row = _row(conn)
    assert (row["state"], row["verified_at"]) == (rules.VERIFIED, NOW + timedelta(hours=1))
    assert tracker.moves == [(REF, DONE)]
    [(ref, said)] = tracker.comments
    assert ref == REF and said.startswith("System health verified this fix") and PR in said
    assert events.emitted == [
        (
            "health_problem_changed",
            {"signature": "sig-a", "state": rules.VERIFIED, "from": rules.FIX_MERGED,
             "reason": "24 quiet hours after its fix was deployed", "goal_id": "g-000000000001"},
        )
    ]  # fmt: skip
    # A verified fix shows on the Health page past its problem's quiet week, and is not asked of anyone.
    with db.connect(autocommit=True) as other:
        store.refresh(other, now=NOW + timedelta(days=5))
        shown = {p["signature"]: p for p in store.listed(other, NOW + timedelta(days=5))}
    assert shown["sig-a"]["fix"]["verified_at"] and shown["sig-a"]["buttons"] == ["open_logs"]
    assert actions.for_health(list(shown.values()), "ask") == []


def test_a_tracker_that_refuses_the_close_leaves_it_for_the_next_pass(conn) -> None:
    _merged(conn, deployed_at=NOW - timedelta(hours=25))
    _advance(Tracker(refuse=True), Events(), Host())
    assert _row(conn)["state"] == rules.FIX_MERGED
    # An issue gone from the tracker has nothing to close: the fix is verified all the same.
    _advance(Tracker(gone=True), Events(), Host())
    assert _row(conn)["state"] == rules.VERIFIED


@pytest.mark.parametrize("was", [rules.FIX_MERGED, rules.VERIFIED])
def test_a_sighting_after_the_deploy_reopens_the_issue_and_files_the_problem_again(conn, was: str) -> None:
    deployed = NOW - timedelta(hours=10)
    _merged(conn, state=was, deployed_at=deployed, deploy_check="Deploy")
    _sighting(conn, deployed + timedelta(hours=2), count=3)
    _sighting(conn, deployed + timedelta(hours=4), count=2, position=2)
    tracker, events = Tracker(), Events()
    _advance(tracker, events, Host())
    row = _row(conn)
    assert (row["state"], row["regressed_count"], row["regressed_seen"]) == (rules.FILED, 1, 5)
    assert row["regressed_at"] == deployed + timedelta(hours=2) and row["goal_id"] is None
    assert tracker.moves == [(REF, TODO)]
    [(_, said)] = tracker.comments
    assert "came back after its fix was deployed" in said and "Logged 5 times since" in said
    assert [(p["from"], p["state"]) for _, p in events.emitted] == [
        (was, rules.REGRESSED),
        (rules.REGRESSED, rules.FILED),
    ]
    # Filed again on its open issue, it waits for the sysadmin in Needs you, even at normal priority.
    conn.execute("UPDATE planner.health_problem SET priority = 'normal' WHERE signature = 'sig-a'")
    shown = store.one(conn, "sig-a", NOW)
    assert shown["buttons"][0] == "fix_it" and shown["fix"]["regressed"] == 1
    [need] = actions.for_health([shown], "ask")
    assert need["action"] == "start_health_goal" and "5 times after its fix was deployed" in need["what"]
    assert actions.for_health([shown], "off") == []


def test_a_regression_the_tracker_refused_to_reopen_is_tried_again(conn) -> None:
    deployed = NOW - timedelta(hours=10)
    _merged(conn, deployed_at=deployed)
    _sighting(conn, deployed + timedelta(hours=1))
    _advance(Tracker(refuse=True), Events(), Host())
    assert (_row(conn)["state"], _row(conn)["regressed_count"]) == (rules.REGRESSED, 1)
    tracker = Tracker()
    _advance(tracker, Events(), Host())
    assert (_row(conn)["state"], _row(conn)["regressed_count"]) == (rules.FILED, 1)
    assert tracker.moves == [(REF, TODO)]


def test_a_fix_under_way_outlives_its_problems_quiet_week(conn) -> None:
    _merged(conn, last_seen=NOW - timedelta(days=9))
    _merged(conn, "sig-b", state=rules.FILED, last_seen=NOW - timedelta(days=9))
    store.refresh(conn, now=NOW)
    left = {r[0] for r in conn.execute("SELECT signature FROM planner.health_problem").fetchall()}
    assert left == {"sig-a"}
    assert [p["signature"] for p in store.listed(conn, NOW)] == ["sig-a"]


def test_the_state_rules_leave_a_fixs_states_to_verification() -> None:
    for was in (rules.FIX_MERGED, rules.VERIFIED, rules.REGRESSED):
        assert rules.state(was, rules.DEFECT, True, True, True, NOW) == was


def test_the_texts_say_when_and_how_often() -> None:
    problem = {"fix_sha": SHA, "fix_pr_url": "", "fix_merged_at": NOW, "deployed_at": NOW, "deploy_check": "Deploy"}
    assert f"commit {SHA[:12]}" in verifying.verified_text(problem)
    said = verifying.regressed_text(problem, 1, NOW, NOW)
    assert "Logged once since, first 2026-12-04 12:00 UTC" in said
