# ruff: noqa: F811 - the conn fixture is imported from test_store
"""Filing one of Muxxy's own defects as an issue, once for its signature, and telling the issue what changed
(health/filing.py, VL-15203). The model is a fake behind the gateway's address; the tracker is a fake too."""

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx
import psycopg
import pytest

from meta_harness import outbound
from meta_harness.health import filing, rules, store
from meta_harness.health.settings import Settings
from meta_harness.outbound import credentials
from meta_harness.run_service import writing
from meta_harness.trackers.base import Issue, TrackerError

from .test_store import NOW, Events, conn, migrated, problem  # noqa: F401

pytestmark = pytest.mark.db

TOKEN = "ghp_" + "a1B2" * 9
HEALTH = Settings(
    suggestions=True,
    file_issues="ask",
    auto_start="off",
    tracker="jira",
    project="VL",
    issue_type="Bug",
    label="muxxy-sysadmin-system-health",
    assignee="acct-1",
    repo="o/muxxy",
    lines=rules.Lines(),
    goal_budget=Decimal("25"),
    goal_budget_mode="block",
    monthly_budget=Decimal("200"),
    starts_per_day=3,
    autonomy="standard",
    auto_merge=False,
)


class Tracker:
    """The tracker System health files to: what it was asked to create, comment, move and assign."""

    scheme = "jira"

    def __init__(self, refuse: bool = False) -> None:
        self.issues: dict[str, Issue] = {}
        self.created: list[tuple[str, str, list[str]]] = []
        self.comments: list[tuple[str, str]] = []
        self.ready: list[str] = []
        self.assigned: list[tuple[str, str]] = []
        self.refuse = refuse

    def bound(self, source: Any) -> "Tracker":
        self.source = source
        return self

    async def list_open(self, repo: str, label: str | None) -> list[Issue]:
        return [i for i in self.issues.values() if i.state == "open" and (label is None or label in i.labels)]

    async def read(self, ref: str) -> Issue:
        return self.issues[ref]

    async def ensure_label(self, repo: str, label: str) -> None:
        pass

    async def create_issue(self, repo: str, title: str, body: str, labels: list[str]) -> Issue:
        outbound.require(title, "a title", outbound.JIRA, title=True)
        outbound.require(body, "a body", outbound.JIRA)
        if self.refuse:
            raise TrackerError("Jira refused the request (400): no such project", retryable=False)
        ref = f"jira:VL-{100 + len(self.issues)}"
        self.issues[ref] = Issue(ref, repo, 100 + len(self.issues), str(title), str(body), list(labels), "open")
        self.created.append((str(title), str(body), list(labels)))
        return self.issues[ref]

    async def comment(self, ref: str, body: str) -> str:
        outbound.require(body, "a comment", outbound.JIRA)
        self.comments.append((ref, str(body)))
        return ""

    async def make_ready(self, ref: str) -> bool:
        self.ready.append(ref)
        return True

    async def assign(self, ref: str, person: str) -> bool:
        self.assigned.append((ref, person))
        return True

    def url(self, ref: str) -> str:
        return f"https://example.atlassian.net/browse/{ref.split(':')[1]}"


class Emitted:
    def __init__(self) -> None:
        self.emitted: list[tuple[str, dict]] = []

    def emit(self, event_type: str, payload: dict, **kw: Any) -> None:
        self.emitted.append((event_type, payload))


class Model:
    """The health_issue job behind a fake gateway: what it was asked, and a draft for each ask."""

    def __init__(self) -> None:
        self.asked: list[dict] = []

    def transport(self) -> httpx.MockTransport:
        def answer(request: httpx.Request) -> httpx.Response:
            self.asked.append(json.loads(request.content))
            data = {
                "title": "The update cap logs an error on every sweep",
                "problem": "A goal at its update cap logs an error each sweep.",
                "fix": "Stop writing updates once the cap is reached, and say so once.",
                "tests": "A goal at its cap sweeps twice and logs nothing.",
            }
            return httpx.Response(200, json={"data": data, "finish_reason": "complete", "usd_cost": "0.0040"})

        return httpx.MockTransport(answer)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """No writing pass, the task policy's redaction off, and a gateway address the fake answers at."""
    passed: list[str] = []

    async def check_all(texts, transport=None):
        passed.extend(texts)
        return [None for _ in texts]

    monkeypatch.setattr(writing, "check_all", check_all)
    monkeypatch.setattr(credentials, "enabled", lambda: False)
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "k")
    return passed


def _seed(conn: psycopg.Connection) -> None:
    """A high defect (30 errors in the last day, with a token in its message) and a normal one."""
    message = f"goal g-073fb2a27c1c reached its cap of 60 updates; push said {TOKEN}"
    store.ingest(
        conn,
        Events(
            [
                problem(
                    1,
                    2,
                    "sig-loud",
                    level="ERROR",
                    count=30,
                    named=["g-073fb2a27c1c"],
                    message=message,
                    logger="meta_harness.planner",
                    path="src/meta_harness/planner/updates.py",
                    line=42,
                ),
                problem(2, 1, "sig-quiet", level="ERROR", named=[], logger="l", path="src/a.py", line=2),
            ]
        ),  # fmt: skip
        now=NOW,
    )
    store.refresh(conn, now=NOW)


def _file(tracker: Tracker, events: Emitted, model: Model, signature: str = "sig-loud", **kw: Any) -> dict:
    health = kw.pop("health", HEALTH)
    return asyncio.run(filing.file(signature, tracker, events, "root@example.com", health, model.transport(), NOW))


def test_a_suggested_defect_is_filed_once_drafted_by_the_model_with_redaction_forced(conn, offline) -> None:
    _seed(conn)
    tracker, events, model = Tracker(), Emitted(), Model()
    filed = _file(tracker, events, model)
    assert filed["ref"] == "jira:VL-100" and filed["linked"] is False
    assert filed["url"] == "https://example.atlassian.net/browse/VL-100"
    # The model read the facts and the code, with the token taken out before it saw them.
    [asked] = model.asked
    assert "sig-loud" in asked["prompt"] and "30 in the last day" in asked["prompt"]
    assert TOKEN not in asked["prompt"] and "[redacted]" in asked["prompt"]
    [(title, body, labels)] = tracker.created
    assert title == "The update cap logs an error on every sweep"
    # The label alone, the settings' issue type and project, moved to pick-up and assigned.
    assert labels == ["muxxy-sysadmin-system-health"]
    assert tracker.source.settings == {"project": "VL", "issue_type": "Bug"} and tracker.source.repos == ("o/muxxy",)
    assert tracker.ready == ["jira:VL-100"] and tracker.assigned == [("jira:VL-100", "acct-1")]
    for heading in ("## Problem", "## Fix", "## Tests", "## What the services logged"):
        assert heading in body
    assert "`sig-loud`" in body and "Paths: src/meta_harness/planner" in body
    assert "`src/meta_harness/planner/updates.py:42`" in body and "g-073fb2a27c1c" in body
    # Redaction forced on, though the task policy has it off; the body went through the writing pass.
    assert TOKEN not in body and "[redacted]" in body
    assert any("## Problem" in text for text in offline) and title not in offline
    assert body.rstrip().splitlines()[-1].startswith("Provenance:")
    row = store.one(conn, "sig-loud", NOW)
    assert (row["state"], row["issue"]) == (
        rules.FILED,
        {"ref": "jira:VL-100", "url": "https://example.atlassian.net/browse/VL-100"},
    )
    assert row["buttons"] == ["dismiss", "open_logs"]
    [(kind, payload)] = events.emitted
    assert kind == "health_issue_filed" and payload["by"] == "root@example.com"
    assert (payload["model"], payload["usd_cost"]) == ("claude:claude-haiku-4-5", "0.0040")
    # A filed problem is not filed again.
    with pytest.raises(store.Refused, match="only a suggested one is filed"):
        _file(tracker, events, model)
    assert len(tracker.created) == 1


def test_an_open_issue_that_holds_the_signature_is_linked_and_commented_on_instead(conn) -> None:
    _seed(conn)
    tracker, events, model = Tracker(), Emitted(), Model()
    tracker.issues["jira:VL-7"] = Issue(
        "jira:VL-7", "o/muxxy", 7, "Cap", "- Signature: `sig-loud`", ["muxxy-sysadmin-system-health"], "open"
    )
    filed = _file(tracker, events, model)
    assert (filed["ref"], filed["linked"], filed["usd_cost"]) == ("jira:VL-7", True, "0")
    assert tracker.created == [] and model.asked == []
    [(ref, said)] = tracker.comments
    assert ref == "jira:VL-7" and "30 in the last day" in said and "linked it to this issue" in said
    assert store.one(conn, "sig-loud", NOW)["state"] == rules.FILED
    # A closed issue holds nothing.
    conn.execute("UPDATE planner.health_problem SET state = 'suggested', issue_ref = NULL WHERE signature = 'sig-loud'")
    tracker.issues["jira:VL-7"].state = "closed"
    assert _file(tracker, events, model)["linked"] is False


def test_nothing_is_filed_while_suggestions_or_system_health_are_off(conn) -> None:
    _seed(conn)
    tracker, events, model = Tracker(), Emitted(), Model()
    off = replace(HEALTH, enabled=False, off_because=("assignee is not set yet",))
    with pytest.raises(store.Refused, match="System health is off: assignee is not set yet. Fix it under"):
        _file(tracker, events, model, health=off)
    with pytest.raises(store.Refused, match="suggestions are off"):
        _file(tracker, events, model, health=replace(HEALTH, suggestions=False))
    assert tracker.created == [] and model.asked == [] and events.emitted == []
    assert store.one(conn, "sig-loud", NOW)["state"] == rules.SUGGESTED
    assert filing.mode(off) == filing.OFF and filing.mode(HEALTH) == filing.ASK


def test_a_refused_issue_leaves_the_problem_suggested_and_says_why(conn) -> None:
    _seed(conn)
    tracker, events, model = Tracker(refuse=True), Emitted(), Model()
    with pytest.raises(filing.FilingError, match="the tracker refused the issue"):
        _file(tracker, events, model)
    row = store.one(conn, "sig-loud", NOW)["row"]
    assert row["state"] == rules.SUGGESTED and row["filing_since"] is None and row["filing_tried_at"] == NOW


def test_automatic_filing_files_only_high_defects_and_waits_an_hour_after_a_failure(conn) -> None:
    _seed(conn)
    events, model = Emitted(), Model()
    refusing = Tracker(refuse=True)
    run = lambda tracker, health, at: asyncio.run(  # noqa: E731
        filing.file_due(tracker, events, health, model.transport(), at)
    )
    # Filing by the button: the sweep files nothing.
    assert run(Tracker(), HEALTH, NOW) == []
    automatic = replace(HEALTH, file_issues="automatic")
    assert run(refusing, automatic, NOW) == [] and len(model.asked) == 1
    # Tried again only after an hour, so a refusing tracker is not drafted for at every sweep.
    assert run(refusing, automatic, NOW + timedelta(minutes=30)) == [] and len(model.asked) == 1
    tracker = Tracker()
    assert run(tracker, automatic, NOW + timedelta(minutes=61)) == ["jira:VL-100"]
    # The normal defect stays suggested, for the Health page's button.
    assert store.one(conn, "sig-quiet", NOW)["state"] == rules.SUGGESTED
    assert events.emitted[-1][1]["by"] == filing.AUTOMATIC


def test_a_filed_issue_is_told_at_most_once_a_day_and_only_when_its_counts_moved_by_half(conn) -> None:
    _seed(conn)
    tracker, events, model = Tracker(), Emitted(), Model()
    _file(tracker, events, model)
    follow = lambda at: asyncio.run(filing.follow(tracker, at))  # noqa: E731
    # Within the day, nothing: whatever moved.
    assert follow(NOW + timedelta(hours=1)) == 0
    # A day on, its 30 errors in a day fell to none: told once, and not again the same day.
    assert follow(NOW + timedelta(hours=25)) == 1
    [(ref, said)] = tracker.comments
    assert ref == "jira:VL-100" and "0 in the last day" in said and "30 in a day" in said
    assert follow(NOW + timedelta(hours=26)) == 0
    # A day later still, the counts barely moved: nothing to say.
    assert follow(NOW + timedelta(hours=50)) == 0
    assert filing.changed({"priority": "high", "day": 30, "week": 30}, {"priority": "high", "day": 20, "week": 45})
    assert not filing.changed({"priority": "high", "day": 30, "week": 30}, {"priority": "high", "day": 20, "week": 30})
    assert filing.changed({"priority": "high", "day": 3, "week": 3}, {"priority": "normal", "day": 3, "week": 3})


def test_an_issue_a_person_closed_dismisses_its_problem_for_good(conn) -> None:
    _seed(conn)
    tracker, events, model = Tracker(), Emitted(), Model()
    _file(tracker, events, model)
    tracker.issues["jira:VL-100"].state = "closed"
    assert asyncio.run(filing.follow(tracker, NOW + timedelta(hours=2))) == 0
    row = store.one(conn, "sig-loud", NOW)
    assert row["state"] == rules.DISMISSED and row["dismissed"]["for"] == "good"
    assert row["dismissed"]["reason"] == filing.CLOSED_REASON and tracker.comments == []


def test_the_issue_quotes_the_three_newest_different_messages(conn) -> None:
    events = [problem(n, 3 - n * 0.1, "sig-m", level="ERROR", message=f"failed at step {n % 4}") for n in range(1, 7)]
    store.ingest(conn, Events(events), now=NOW)
    samples = store.one(conn, "sig-m", NOW)["row"]["samples"]
    assert samples == ["failed at step 2", "failed at step 1", "failed at step 0"]
