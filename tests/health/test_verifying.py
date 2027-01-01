# ruff: noqa: F811 - the conn fixture is imported from test_store
"""A merged fix waits for the deploy that holds it, is verified after 24 quiet hours read, and a problem that comes
back after the deploy reopens its issue and is filed again (health/verifying.py, VL-15206). The tracker, the code
host and the event service are fakes."""

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import psycopg
import pytest

from meta_harness import code_hosts, db
from meta_harness.health import decisions, feeds, fix_feed, rules, store, verifying
from meta_harness.health.settings import LABEL
from meta_harness.planner import actions, repos
from meta_harness.code_hosts import FAILED, PASSED, CheckRun
from meta_harness.trackers.base import CLOSED_DONE, CLOSED_WONT_DO, DONE, TODO, Issue, TrackerError

from .test_store import NOW, conn, migrated  # noqa: F401

pytestmark = pytest.mark.db

REPO = "o/muxxy"
SHA = "a" * 40
NEWEST = "b" * 40
PR = f"https://github.com/{REPO}/pull/7"
REF = "jira:VL-100"
OUTAGE = TrackerError("Jira refused the request (503): try later")
REFUSED = TrackerError("Jira refused the request (400): no transition to Done", retryable=False, status=400)


class Tracker:
    """The problem's issue, as a person may have left it: its state, its comments and the moves asked of it."""

    def __init__(self, state: str = "closed", closed_as: str = CLOSED_DONE, gone: bool = False) -> None:
        self.state, self.closed_as, self.gone = state, closed_as, gone
        self.comments: list[tuple[str, str]] = []
        # Each status asked for, and each label taken off ("-label"), in order.
        self.moves: list[tuple[str, str]] = []
        # It was filed with System health's label.
        self.labels = [LABEL]
        # What the next calls of each kind raise, in turn.
        self.fail: dict[str, list[Exception]] = {"comment": [], "set_status": []}

    def named(self, scheme: str, why: str) -> "Tracker":
        return self

    def _gone(self) -> None:
        if self.gone:
            raise TrackerError("Jira refused the request (404): Issue does not exist", retryable=False, status=404)

    async def read(self, ref: str) -> Issue:
        self._gone()
        closed_as = self.closed_as if self.state != "open" else ""
        return Issue(ref, REPO, 100, "t", "b", list(self.labels), self.state, closed_as=closed_as)

    async def remove_label(self, ref: str, label: str) -> None:
        self._gone()
        self.moves.append((ref, f"-{label}"))
        self.labels = [name for name in self.labels if name != label]

    async def comment(self, ref: str, body: str) -> str:
        self._gone()
        if self.fail["comment"]:
            raise self.fail["comment"].pop(0)
        self.comments.append((ref, str(body)))
        return ""

    async def set_status(self, ref: str, status: str) -> str:
        self._gone()
        if self.fail["set_status"]:
            raise self.fail["set_status"][0]
        self.moves.append((ref, status))
        self.state = "open" if status == TODO else "closed"
        self.closed_as = "" if status == TODO else CLOSED_DONE
        return status


def run(name: str, status: str = "completed", ended: str | None = PASSED, done: datetime | None = None, **more: Any):
    return CheckRun(name, status, ended, "", completed_at=done.isoformat() if done else None, **more)


class Host:
    """The code host: each commit's checks, and the default branch's newest commit, which holds the merge or not."""

    def __init__(self, runs: dict[str, list[CheckRun]] | None = None, newest: str | None = NEWEST) -> None:
        self.runs, self.newest = runs or {}, newest
        self.asked: list[str] = []

    async def newest_containing(self, repo: str, base: str, sha: str) -> str | None:
        return self.newest

    async def check_runs(self, repo: str, sha: str) -> list[CheckRun]:
        self.asked.append(sha)
        return self.runs.get(sha, [])


class Events:
    """The event service: the merge's checks as the run service recorded them, and what verification records."""

    def __init__(self, checks: list[tuple[dict[str, Any], datetime]] | None = None) -> None:
        self.stored = [
            {"position": n + 1, "event_type": "merge_checks", "task_id": "t-1", "time_utc": at.isoformat(),
             "payload": payload}
            for n, (payload, at) in enumerate(checks or [])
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
def no_check_named(monkeypatch: pytest.MonkeyPatch, conn) -> None:
    """A repo whose settings name no deploy check, unless a test names one; sightings read up to now."""
    monkeypatch.setattr(repos, "settings", lambda name: repos.Repo(name, "github", [], ""))
    conn.execute("UPDATE planner.health_cursor SET read_through = %s", (NOW + timedelta(days=30),))


def _named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repos, "settings", lambda name: repos.Repo(name, "github", [], "Deploy"))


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


@pytest.mark.parametrize(("contains", "paused"), [(True, False), (False, True)])
def test_only_a_confirmed_descendant_resumes_verification_after_a_release(
    conn: psycopg.Connection, monkeypatch: pytest.MonkeyPatch, contains: bool, paused: bool
) -> None:
    deployed = NOW - timedelta(days=1)
    signature = _merged(conn, deployed_at=deployed, deploy_check="Deploy")
    conn.execute(
        "INSERT INTO planner.health_deploy (deploy_id, commit, started_at, ended_at, outcome) "
        "VALUES ('next', %s, %s, %s, 'updated')",
        (NEWEST, NOW - timedelta(hours=3), NOW - timedelta(hours=2)),
    )
    compare = AsyncMock(side_effect=[code_hosts.CodeHostError("unavailable"), contains])
    monkeypatch.setattr(code_hosts.GitHub, "contains", compare)
    events = Events()
    with pytest.raises(code_hosts.CodeHostError):
        asyncio.run(fix_feed.check_releases(events, NOW))
    assert fix_feed._changed(conn, signature, SHA, deployed, NOW) and events.emitted == []
    asyncio.run(fix_feed.check_releases(events, NOW))
    assert fix_feed._changed(conn, signature, SHA, deployed, NOW) is paused
    asyncio.run(fix_feed.check_releases(events, NOW))
    assert compare.await_count == 2
    assert events.emitted == [(feeds.CHANGED, {"feed": feeds.RELEASES})], "only the turn that learned something"
    compare.assert_awaited_with(REPO, NEWEST, SHA)
    conn.execute("UPDATE planner.health_deploy SET outcome='rolled_back'")
    assert fix_feed._changed(conn, signature, SHA, deployed, NOW)


def test_a_merge_waits_for_its_deploy_check_to_succeed_on_a_commit_that_holds_it(conn, monkeypatch) -> None:
    _named(monkeypatch)
    _merged(conn, merged_hours_ago=1)
    tracker, events = Tracker(), Events()
    # The default branch does not hold the merge yet, and the merge is new: it waits, and the row says for what.
    _advance(tracker, events, Host(newest=None))
    row = _row(conn)
    assert (row["state"], row["deployed_at"], row["deploy_check"]) == (rules.FIX_MERGED, None, "Deploy")
    assert row["deploy_note"] == "waits for Deploy to pass on a commit that holds the merge"
    # Running, skipped or neutral: nothing deployed.
    for still in (
        run("Deploy", "in_progress", None),
        run("Deploy", skipped=True),
        run("Deploy", neutral=True),
    ):
        _advance(tracker, events, Host({NEWEST: [still]}))
        assert _row(conn)["deployed_at"] is None
    # It succeeded on the newest commit: deployed when it completed, not when this pass saw it.
    done = NOW - timedelta(hours=2)
    _advance(tracker, events, Host({NEWEST: [run("Deploy", done=done)]}))
    row = _row(conn)
    assert (row["state"], row["deployed_at"], row["deploy_note"], row["deploy_assumed"]) == (
        rules.FIX_MERGED, done, None, False,
    )  # fmt: skip
    assert store.one(conn, "sig-a", NOW)["fix"]["deployed_at"] == done.isoformat()


def test_a_deploy_on_the_merge_commit_itself_counts_and_a_pending_record_asks_the_host(conn) -> None:
    _merged(conn)
    done = NOW - timedelta(hours=29)
    # The run service's record is still pending, so it names no check: the merge's own checks say which deploys.
    events = Events([({"merge_sha": SHA, "state": "pending", "failed": []}, NOW)])
    _advance(Tracker(), events, Host({SHA: [run("lint", done=done), run("Deploy to Cloud Run", done=done)]}))
    row = _row(conn)
    assert (row["deployed_at"], row["deploy_check"], row["deploy_assumed"]) == (done, "Deploy to Cloud Run", False)


def test_with_no_deploy_check_the_merge_time_stands_only_once_the_checks_ended(conn) -> None:
    _merged(conn, merged_hours_ago=1)
    # The merge's checks still run, and none says it deploys: it waits.
    _advance(Tracker(), Events(), Host({SHA: [run("lint", "in_progress", None)]}))
    assert _row(conn)["deployed_at"] is None
    assert _row(conn)["deploy_note"] == "waits for the merge's checks to say which one deploys"
    # They ended, and none deploys: the repo has no deploy check, and the 24 hours count from the merge.
    _advance(Tracker(), Events(), Host({SHA: [run("lint")]}))
    row = _row(conn)
    assert row["deployed_at"] == NOW - timedelta(hours=1) and row["deploy_assumed"] is True
    assert "has no deploy check" in row["deploy_note"] and "Configuration, Repos" in row["deploy_note"]


def test_a_deploy_muxxy_cannot_see_stands_at_the_merge_after_3_hours(conn) -> None:
    _merged(conn, merged_hours_ago=1, fix_repo=None)
    _merged(conn, "sig-b", merged_hours_ago=4, fix_repo=None)
    _advance(Tracker(), Events(), Host())
    assert _row(conn)["deployed_at"] is None
    row = _row(conn, "sig-b")
    assert row["deploy_assumed"] is True and "cannot read the deploys" in row["deploy_note"]


@pytest.mark.parametrize("age", [timedelta(hours=26), timedelta(minutes=2)])
def test_after_the_switch_neither_a_raw_log_nor_a_quiet_day_moves_an_unlinked_fix(conn, age: timedelta) -> None:
    _merged(conn, deployed_at=NOW - timedelta(hours=25), deploy_check="Deploy")
    _sighting(conn, NOW - age)
    conn.execute("UPDATE planner.health_cursor SET read_through = %s", (NOW,))
    tracker, events = Tracker(state="open"), Events()
    conn.execute(
        "UPDATE planner.health_generation SET live=%s, completed_at=%s, delivery_ok=true", (decisions.GENERATION, NOW)
    )
    try:
        _advance(tracker, events, Host())
        assert _row(conn)["state"] == rules.FIX_MERGED
        assert tracker.moves == [] and tracker.comments == []
    finally:
        conn.execute("UPDATE planner.health_generation SET live='legacy', completed_at=NULL, delivery_ok=false")


def test_24_quiet_hours_read_verify_the_fix_moving_the_issue_to_done_then_saying_so_once(conn) -> None:
    deployed = NOW - timedelta(hours=25)
    _merged(conn, deployed_at=deployed, deploy_check="Deploy")
    # A sighting before the deploy is the old code's, held records included: they count when they began.
    _sighting(conn, deployed - timedelta(minutes=50), count=5)
    # The sightings are not read through the quiet day yet: it waits.
    conn.execute("UPDATE planner.health_cursor SET read_through = %s", (deployed + timedelta(hours=23),))
    tracker, events = Tracker(state="open"), Events()
    _advance(tracker, events, Host())
    assert _row(conn)["state"] == rules.FIX_MERGED and tracker.moves == []
    conn.execute("UPDATE planner.health_cursor SET read_through = %s", (NOW,))
    # The comment fails once, in an outage: the issue is done, and the next pass says why, once.
    tracker.fail["comment"] = [OUTAGE]
    _advance(tracker, events, Host())
    assert (_row(conn)["state"], tracker.moves, tracker.comments) == (rules.FIX_MERGED, [(REF, DONE)], [])
    _advance(tracker, events, Host())
    row = _row(conn)
    assert (row["state"], row["verified_at"], row["verified_commented"]) == (rules.VERIFIED, NOW, True)
    assert tracker.moves == [(REF, DONE)]
    [(ref, said)] = tracker.comments
    assert ref == REF and said.startswith("System health verified this fix") and PR in said
    # Its goal is no sysadmin goal, so the record names none: only the sysadmin reads it (verifying.record).
    assert events.emitted == [
        (
            "health_problem_changed",
            {"signature": "sig-a", "state": rules.VERIFIED, "from": rules.FIX_MERGED,
             "reason": "24 quiet hours after its fix was deployed"},
        )
    ]  # fmt: skip
    # A verified fix shows on the Health page past its problem's quiet week, and is not asked of anyone.
    with db.connect(autocommit=True) as other:
        store.refresh(other, now=NOW + timedelta(days=5))
        shown = {p["signature"]: p for p in store.listed(other, NOW + timedelta(days=5))}
    assert shown["sig-a"]["fix"]["verified_at"] and shown["sig-a"]["buttons"] == ["open_logs"]
    assert actions.for_health(list(shown.values()), "ask") == []


def test_a_person_who_closed_the_issue_as_wont_do_is_left_alone(conn) -> None:
    _merged(conn, deployed_at=NOW - timedelta(hours=25))
    tracker = Tracker(closed_as=CLOSED_WONT_DO)
    _advance(tracker, Events(), Host())
    row = _row(conn)
    assert row["state"] == rules.VERIFIED and tracker.moves == [] and tracker.comments == []
    assert "closed VL-100 as won't do" in row["fix_error"].replace("jira:", "")


def test_a_close_the_tracker_refuses_for_good_is_said_once_and_given_up_after_a_bound(conn, caplog) -> None:
    _merged(conn, deployed_at=NOW - timedelta(hours=25))
    tracker = Tracker(state="open")
    tracker.fail["set_status"] = [REFUSED]
    with caplog.at_level(logging.WARNING, logger="meta_harness.health"):
        for _ in range(verifying.MAX_TRIES):
            _advance(tracker, Events(), Host())
            assert _row(conn)["state"] == rules.FIX_MERGED
    assert caplog.text.count("is refused") == 1
    assert _row(conn)["fix_tries"] == verifying.MAX_TRIES
    _advance(tracker, Events(), Host())
    row = _row(conn)
    assert (
        row["state"] == rules.VERIFIED
        and "would not close" in row["fix_error"]
        and "Close it there" in row["fix_error"]
    )
    assert row["fix_tries"] == 0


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
    # The label comes off before the issue opens, so a goal that watches it never takes up the issue again.
    assert tracker.moves == [(REF, f"-{LABEL}"), (REF, TODO)] and row["issue_labeled"] is False
    [(_, said)] = tracker.comments
    assert "came back after its fix was deployed" in said and "Logged 5 times since" in said
    assert [(p["from"], p["state"]) for _, p in events.emitted] == [
        (was, rules.REGRESSED),
        (rules.REGRESSED, rules.FILED),
    ]
    # Filed again on its open issue, it waits for the sysadmin in Needs you, even at normal priority.
    conn.execute("UPDATE planner.health_problem SET priority = 'normal' WHERE signature = 'sig-a'")
    shown = store.one(conn, "sig-a", NOW)
    assert shown["buttons"][0] == "send" and shown["refiled"] == "regressed" and shown["fix"] is None
    assert shown["regressed"] == {"count": 1, "at": (deployed + timedelta(hours=2)).isoformat(), "seen": 5}
    [need] = actions.for_health([shown], "ask")
    assert need["action"] == actions.SEND_TO_SELF_HEALING and "5 times after its fix was deployed" in need["what"]
    # With filing off, no issue gets the label, so nothing is asked.
    off = {**shown, "buttons": list(shown["buttons"])}
    store.final(off, "off")
    assert actions.for_health([off], "off") == []


def test_a_return_after_an_assumed_deploy_is_reported_but_not_counted(conn) -> None:
    deployed = NOW - timedelta(hours=10)
    _merged(conn, deployed_at=deployed, deploy_assumed=True)
    _sighting(conn, deployed + timedelta(hours=1))
    _advance(Tracker(), Events(), Host())
    row = _row(conn)
    assert (row["state"], row["regressed_count"], row["regressed_seen"]) == (rules.FILED, 0, 1)
    assert store.one(conn, "sig-a", NOW)["refiled"] == "regressed"


def test_a_return_on_an_issue_a_person_closed_as_wont_do_dismisses_it_for_good(conn) -> None:
    deployed = NOW - timedelta(hours=10)
    _merged(conn, deployed_at=deployed)
    _sighting(conn, deployed + timedelta(hours=1))
    tracker = Tracker(closed_as=CLOSED_WONT_DO)
    _advance(tracker, Events(), Host())
    row = _row(conn)
    assert (row["state"], row["dismissed_until"], tracker.moves, tracker.comments) == (rules.DISMISSED, None, [], [])


def test_a_return_on_an_issue_another_goal_holds_leaves_the_issue_alone(conn, monkeypatch) -> None:
    monkeypatch.setattr(verifying, "_holder", lambda ref, goal: "g-0000000000aa")
    deployed = NOW - timedelta(hours=10)
    _merged(conn, deployed_at=deployed)
    _sighting(conn, deployed + timedelta(hours=1))
    tracker = Tracker()
    _advance(tracker, Events(), Host())
    row = _row(conn)
    assert (row["state"], tracker.moves, tracker.comments) == (rules.FILED, [], [])
    assert "belongs to goal g-0000000000aa" in row["fix_error"]


def test_a_reopen_the_tracker_refuses_for_good_files_the_problem_again_after_a_bound(conn) -> None:
    deployed = NOW - timedelta(hours=10)
    _merged(conn, deployed_at=deployed)
    _sighting(conn, deployed + timedelta(hours=1))
    tracker = Tracker()
    tracker.fail["set_status"] = [REFUSED]
    for _ in range(verifying.MAX_TRIES):
        _advance(tracker, Events(), Host())
        assert _row(conn)["state"] == rules.REGRESSED
    assert _row(conn)["regressed_count"] == 1
    _advance(tracker, Events(), Host())
    row = _row(conn)
    assert row["state"] == rules.FILED and "would not open" in row["fix_error"] and row["regressed_count"] == 1


def test_a_fix_whose_deploy_never_passed_in_a_week_is_filed_again_and_asked_of_the_sysadmin(conn, monkeypatch) -> None:
    _named(monkeypatch)
    _merged(conn, merged_hours_ago=8 * 24)
    tracker = Tracker()
    _advance(tracker, Events(), Host({NEWEST: [run("Deploy", ended=FAILED)]}))
    row = _row(conn)
    assert (row["state"], row["fix_stale_at"], row["regressed_count"]) == (rules.FILED, NOW, 0)
    assert tracker.moves == [(REF, f"-{LABEL}"), (REF, TODO)] and "did not pass in the 7 days" in tracker.comments[0][1]
    shown = store.one(conn, "sig-a", NOW)
    [need] = actions.for_health([shown], "ask")
    assert need["action"] == actions.SEND_TO_SELF_HEALING and "did not pass within 7 days" in need["what"]


def test_a_fix_that_waits_or_came_back_may_be_dismissed(conn) -> None:
    _merged(conn)
    assert store.one(conn, "sig-a", NOW)["buttons"] == ["dismiss", "open_logs"]
    store.dismiss(conn, "sig-a", "week", "the deploy is someone else's", "root@example.com", NOW)
    assert _row(conn)["state"] == rules.DISMISSED


def test_a_fix_under_way_outlives_its_problems_quiet_week(conn) -> None:
    _merged(conn, last_seen=NOW - timedelta(days=9))
    _merged(conn, "sig-b", state=rules.FILED, last_seen=NOW - timedelta(days=9))
    store.refresh(conn, now=NOW)
    left = {r[0] for r in conn.execute("SELECT signature FROM planner.health_problem").fetchall()}
    assert left == {"sig-a"}
    assert [p["signature"] for p in store.listed(conn, NOW)] == ["sig-a"]


def test_the_ingest_says_how_far_the_sightings_are_read(conn) -> None:
    from meta_harness import problems
    from .test_store import Events as Reported
    from .test_store import problem

    conn.execute("UPDATE planner.health_cursor SET read_through = NULL")
    store.ingest(conn, Reported([problem(1, 3)]), NOW)
    assert store.read_through(conn) == NOW - store.SETTLED - timedelta(seconds=problems.REPORT_SECONDS)


def test_a_failure_in_the_last_batch_cannot_let_verification_close_the_issue(conn) -> None:
    from .test_store import Events as Reported
    from .test_store import batch

    deadline = NOW - timedelta(seconds=65)
    deployed = deadline - timedelta(days=1)
    _merged(conn, "a" * 24, deployed_at=deployed, deploy_check="Deploy")
    occurred = deadline - timedelta(seconds=5)
    report = batch(1, 1, occurred, occurred)
    report["time_utc"] = (deadline + timedelta(seconds=30)).isoformat()
    conn.execute("UPDATE planner.health_cursor SET position = 0, read_through = NULL")
    tracker = Tracker(state="open")
    assert store.ingest(conn, Reported([report]), NOW) == 0
    _advance(tracker, Events(), Host())
    assert _row(conn, "a" * 24)["state"] == rules.FIX_MERGED and tracker.moves == []
    assert store.ingest(conn, Reported([report]), NOW + timedelta(minutes=1)) == 1
    assert store.seen_after(conn, "a" * 24, deployed)[0].at == occurred


def test_the_state_rules_leave_a_fixs_states_to_verification() -> None:
    for was in (rules.FIX_MERGED, rules.VERIFIED, rules.REGRESSED):
        assert rules.state(was, rules.DEFECT, True, True, True, NOW) == was


def test_the_texts_say_when_and_how_often() -> None:
    problem = {"fix_sha": SHA, "fix_pr_url": "", "fix_merged_at": NOW, "deployed_at": NOW, "deploy_check": "Deploy"}
    assert f"commit {SHA[:12]}" in verifying.verified_text(problem)
    said = verifying.regressed_text(problem, 1, NOW, NOW)
    # In the display setting's time zone, named, since a tracker's reader may be in any time zone.
    assert "Logged once since, first Dec 4, 2026, 6:00 AM CST" in said
