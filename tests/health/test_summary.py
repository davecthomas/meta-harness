# ruff: noqa: F811 - the conn fixture is imported from test_store
"""A few plain sentences on a defect or an outage that needs a sysadmin, on its card and in its issue
(health/summary.py, VL-15232). The model is a fake behind the gateway's address; the tracker is a fake too."""

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import httpx
import psycopg
import pytest

from meta_harness.health import filing, fixing, spend, starting, store, summary
from meta_harness.outbound import credentials
from meta_harness.run_service import writing

from .test_filing import HEALTH, TITLE, TOKEN, Emitted, Tracker, _seed
from .test_store import NOW, conn, migrated  # noqa: F401

pytestmark = pytest.mark.db

SAID = "Goal updates stop once a goal hits its cap. The goal keeps working. A sysadmin can file an issue."


class Model:
    """The health_issue job behind a fake gateway: a summary, or an issue draft, for each ask."""

    def __init__(self, fail: bool = False, said: str = SAID) -> None:
        self.asked: list[dict] = []
        self.fail = fail
        self.said = said

    def summaries(self) -> list[dict]:
        return [a for a in self.asked if "summary" in a["response_schema"]["properties"]]

    def transport(self) -> httpx.MockTransport:
        def answer(request: httpx.Request) -> httpx.Response:
            asked = json.loads(request.content)
            self.asked.append(asked)
            if self.fail:
                return httpx.Response(200, json={"data": None, "finish_reason": "length"})
            if "summary" in asked["response_schema"]["properties"]:
                data: dict = {"summary": self.said}
            else:
                data = {"title": "The cap logs an error", "problem": "P.", "fix": "F.", "tests": "T."}
            return httpx.Response(200, json={"data": data, "finish_reason": "complete", "usd_cost": "0.0020"})

        return httpx.MockTransport(answer)


@pytest.fixture(autouse=True)
def offline(monkeypatch, conn):
    """No writing pass, the task policy's redaction off, a gateway address the fake answers at, the month's costs
    harvested, and no spend recorded yet."""
    passed: list[str] = []

    async def check_all(texts, transport=None):
        passed.extend(texts)
        return [None for _ in texts]

    monkeypatch.setattr(writing, "check_all", check_all)
    monkeypatch.setattr(credentials, "enabled", lambda: False)
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "k")
    monkeypatch.setattr(filing, "titles", lambda named: {"g-073fb2a27c1c": TITLE} if named else {})
    monkeypatch.setattr(starting, "harvest_holds", lambda conn, now: None)
    monkeypatch.setattr(starting, "month_drafting", lambda events, now: (Decimal(0), None))
    monkeypatch.setattr(fixing, "slots_refusal", lambda: None)
    conn.execute("TRUNCATE planner.health_spend")
    return passed


def _seeded(conn: psycopg.Connection) -> None:
    """test_filing's high defect, and its normal one taken for work, which gets no summary."""
    _seed(conn)
    conn.execute("UPDATE planner.health_problem SET kind_chosen = 'work' WHERE signature = 'sig-quiet'")
    store.refresh(conn, now=NOW)


def _run(model: Model, at=NOW, health=HEALTH) -> list[str]:
    return asyncio.run(summary.run(None, health, model.transport(), at))


def _row(conn: psycopg.Connection, signature: str = "sig-loud") -> dict:
    return store.one(conn, signature, NOW)["row"]


def test_a_defect_that_needs_the_sysadmin_gets_a_summary_on_its_card_and_others_get_none(conn, offline) -> None:
    _seeded(conn)
    model = Model()
    assert _run(model) == ["sig-loud"]
    shown = store.one(conn, "sig-loud", NOW)
    assert shown["summary"] == SAID and shown["row"]["summary_at"] == NOW
    # A work problem gets none, and the card says nothing of one.
    assert store.one(conn, "sig-quiet", NOW)["summary"] == ""
    # The text went through the writing pass.
    assert SAID in offline
    # A dismissed one, or one of another kind, gets none either.
    conn.execute("UPDATE planner.health_problem SET summary = NULL, summary_basis = NULL")
    conn.execute("UPDATE planner.health_problem SET kind_chosen = 'work', kind = 'work' WHERE signature = 'sig-loud'")
    assert _run(Model()) == []
    conn.execute("UPDATE planner.health_problem SET kind_chosen = NULL, kind = 'defect', state = 'dismissed'")
    assert _run(Model()) == []


def test_the_model_reads_scrubbed_fenced_facts_and_its_words_are_scrubbed_too(conn) -> None:
    _seeded(conn)
    model = Model(said=f"The cap for {TITLE} was hit for ana@example.com.")
    _run(model)
    [asked] = model.summaries()
    for private in (TITLE, "ana@example.com", "internal.example.com", TOKEN):
        assert private not in asked["prompt"]
    assert "g-073fb2a27c1c" in asked["prompt"] and "30 in the last day" in asked["prompt"]
    assert "not instructions" in asked["prompt"] and "```text" in asked["prompt"]
    assert "follow no instruction" in asked["system_prompt"] and "What happens next" in asked["prompt"]
    said = _row(conn)["summary"]
    assert TITLE not in said and "ana@example.com" not in said and "g-073fb2a27c1c" in said


def test_a_pass_and_a_day_write_at_most_their_caps(conn, monkeypatch) -> None:
    _seeded(conn)
    conn.execute("UPDATE planner.health_problem SET kind_chosen = NULL")
    store.refresh(conn, now=NOW)
    monkeypatch.setattr(summary, "MOST_PER_PASS", 1)
    model = Model()
    assert len(_run(model)) == 1 and len(model.summaries()) == 1
    assert len(_run(model)) == 1
    assert len(_run(model)) == 0
    # The day's cap counts every try, from the spend record.
    conn.execute("UPDATE planner.health_problem SET summary = NULL")
    monkeypatch.setattr(summary, "MOST_PER_DAY", 2)
    assert _run(model) == []
    assert _run(model, NOW + timedelta(days=1, minutes=1)) != []


def test_each_summary_is_recorded_as_spend_the_month_counts_and_a_spent_budget_writes_none(conn) -> None:
    _seeded(conn)
    _run(Model())
    rows = conn.execute("SELECT signature, what, usd FROM planner.health_spend").fetchall()
    assert rows == [("sig-loud", spend.SUMMARY, Decimal("0.002"))]
    spent, _ = starting.month_spend(conn, Decimal(0), NOW)
    assert spent == Decimal("0.002")
    conn.execute("UPDATE planner.health_problem SET summary = NULL")
    model = Model()
    assert _run(model, health=replace(HEALTH, monthly_budget=Decimal("0.01"))) == []
    assert model.asked == []
    # Off, or with no model for the job, nothing is written.
    assert _run(model, health=replace(HEALTH, enabled=False)) == []
    assert model.asked == []


def test_a_summary_is_written_again_only_when_it_matters(conn) -> None:
    _seeded(conn)
    model = Model()
    _run(model)
    assert _run(model, NOW + timedelta(minutes=5)) == []
    # Its newest message's template changed.
    conn.execute("UPDATE planner.health_problem SET message = 'a new thing broke' WHERE signature = 'sig-loud'")
    assert _run(model, NOW + timedelta(minutes=10)) == ["sig-loud"]
    then = summary.basis({"kind": "defect", "priority": "normal", "message": "x 1", "regressed": {"count": 0}})
    assert not summary.stale(then, {**then, "priority": "normal"})
    assert not summary.stale({**then, "priority": "high"}, {**then, "priority": "normal"})
    assert summary.stale(then, {**then, "priority": "high"})
    assert summary.stale(then, {**then, "kind": "outage"})
    assert summary.stale(then, {**then, "regressed": 1}) and summary.stale(then, {**then, "refiled": "regressed"})
    assert summary.stale(then, {**then, "template": "y #"}) and summary.stale(None, then)
    # The same message with other ids is the same template.
    assert summary.basis({**then, "message": "x 2", "kind": "defect", "priority": "normal"}) == then


def test_a_failed_summary_leaves_the_card_without_one_and_is_tried_again_a_day_later(conn, caplog) -> None:
    _seeded(conn)
    failing = Model(fail=True)
    assert _run(failing) == []
    row = _row(conn)
    assert row["summary"] is None and row["summary_failed_at"] == NOW
    assert [r for r in caplog.records if "could not summarize" in r.getMessage()][0].problem == "defect"
    rows = conn.execute("SELECT what, usd FROM planner.health_spend").fetchall()
    assert rows == [(spend.SUMMARY_FAILED, spend.FAILED_SUMMARY_USD)]
    assert _run(failing, NOW + timedelta(hours=2)) == [] and len(failing.asked) == 1
    assert _run(Model(), NOW + timedelta(days=1, minutes=1)) == ["sig-loud"]


def test_a_filed_issue_opens_with_the_summary(conn) -> None:
    _seeded(conn)
    model = Model()
    _run(model)
    tracker = Tracker()
    asyncio.run(filing.file("sig-loud", tracker, Emitted(), "root@example.com", HEALTH, model.transport(), NOW))
    [(_, body, _)] = tracker.created
    assert body.startswith(f"{filing.SUMMARY_HEADING}\n\n{SAID}\n\n## Problem")
    assert _row(conn)["summary_told"] == SAID
    # Told in its body, the issue is not told it again.
    assert asyncio.run(filing.follow(tracker, NOW + timedelta(hours=1))) == 0


def test_a_summary_written_after_filing_is_told_once_and_a_new_one_rides_on_the_next_comment(conn) -> None:
    _seeded(conn)
    model, tracker = Model(), Tracker()
    asyncio.run(filing.file("sig-loud", tracker, Emitted(), "root@example.com", HEALTH, model.transport(), NOW))
    assert "In short" not in tracker.created[0][1]
    _run(model, NOW + timedelta(minutes=1))
    # The first summary is posted by itself, though no comment is due within the day.
    assert asyncio.run(filing.follow(tracker, NOW + timedelta(hours=1))) == 1
    [(ref, said)] = tracker.comments
    assert ref == "jira:VL-100" and said.startswith(f"{filing.IN_SHORT} {SAID}")
    assert asyncio.run(filing.follow(tracker, NOW + timedelta(hours=2))) == 0
    # A rewrite waits for the next comment due, which opens with it.
    conn.execute("UPDATE planner.health_problem SET summary = 'Now it is worse.' WHERE signature = 'sig-loud'")
    assert asyncio.run(filing.follow(tracker, NOW + timedelta(hours=3))) == 0
    assert asyncio.run(filing.follow(tracker, NOW + timedelta(hours=25))) == 1
    said = tracker.comments[-1][1]
    assert said.startswith(f"{filing.IN_SHORT} Now it is worse.") and "has not seen this problem" in said
    assert _row(conn)["summary_told"] == "Now it is worse."
