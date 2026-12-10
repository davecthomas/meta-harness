# ruff: noqa: F811 - the conn fixture is imported from test_store
"""A few plain sentences on a defect or an outage that needs Muxxy, on its card and in its issue
(health/summary.py, VL-15232). The model is a fake behind the gateway's address; the tracker is a fake too."""

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import httpx
import psycopg
import pytest

from meta_harness import outbound, owners
from meta_harness.health import filing, fixing, spend, starting, store, summary
from meta_harness.outbound import credentials
from meta_harness.planner.store import OPEN_GOAL_STATUSES
from meta_harness.run_service import writing

from .test_filing import HEALTH, TITLE, TOKEN, Emitted, Tracker
from .test_filing import _seed as _seed_both
from .test_store import NOW, conn, migrated  # noqa: F401
from meta_harness import work


@pytest.fixture(autouse=True)
def named_work():
    """The work these tests call the model for is named, as the pass or the request that calls it in a service
    names it: a call that names nobody is refused (meta_harness/ai.py)."""
    with work.Work.for_deployment("a test").run():
        yield


pytestmark = pytest.mark.db

SAID = "Goal updates stop once a goal hits its cap. The goal itself keeps working."


class Model:
    """The health_issue job behind a fake gateway: a summary, or an issue draft, for each ask."""

    def __init__(self, fail: bool = False, said: str = SAID, cost: str = "0.0020") -> None:
        self.asked: list[dict] = []
        self.fail = fail
        self.said = said
        self.cost = cost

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
            return httpx.Response(200, json={"data": data, "finish_reason": "complete", "usd_cost": self.cost})

        return httpx.MockTransport(answer)


@pytest.fixture(autouse=True)
def offline(monkeypatch, conn):
    """No writing pass, the task policy's redaction off, a gateway address the fake answers at, the month's costs
    harvested, and no spend recorded yet: no other test's sysadmin goal has spent this month or may spend the task
    policy's max_goal_usd against it."""
    passed: list[str] = []

    async def check_all(texts, transport=None, **how):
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
    conn.execute(
        "UPDATE planner.goal SET status = 'canceled' WHERE audience = %s AND status = ANY(%s)",
        (owners.SYSADMIN, list(OPEN_GOAL_STATUSES)),
    )
    conn.execute("UPDATE planner.goal SET spent_usd = 0 WHERE audience = %s", (owners.SYSADMIN,))
    conn.execute("DELETE FROM costs.daily_cost WHERE operator = %s", (owners.SYSTEM,))
    yield passed
    conn.execute("UPDATE planner.health_cursor SET summary_held = NULL, summary_held_config = NULL")


def _run(model: Model, at=NOW, health=HEALTH) -> list[str]:
    return asyncio.run(summary.run(None, health, model.transport(), at))


def _seed(conn: psycopg.Connection) -> None:
    """One high defect, and beside it a problem a sysadmin dismissed for good, which gets no summary."""
    _seed_both(conn)
    conn.execute(
        "UPDATE planner.health_problem SET state = 'dismissed', dismissed_for = 'good', dismissed_at = now(), "
        "dismissed_by = 'root@example.com', dismissed_reason = 'known' WHERE signature = 'sig-quiet'"
    )


def _row(conn: psycopg.Connection, signature: str = "sig-loud") -> dict:
    return store.one(conn, signature, NOW)["row"]


def _spent(conn: psycopg.Connection) -> list[tuple]:
    return conn.execute("SELECT signature, what, usd FROM planner.health_spend ORDER BY id").fetchall()


def _follow(tracker: Tracker, hours: float) -> int:
    return asyncio.run(filing.follow(tracker, NOW + timedelta(hours=hours)))


def _file(tracker: Tracker, model: Model) -> None:
    asyncio.run(filing.file("sig-loud", tracker, Emitted(), "root@example.com", HEALTH, model.transport(), NOW))


def test_a_problem_gets_a_summary_and_a_next_step_on_its_card_and_a_dismissed_one_gets_none(conn, offline):
    _seed(conn)
    model = Model()
    assert _run(model) == ["sig-loud"]
    shown = store.one(conn, "sig-loud", NOW)
    assert shown["summary"] == SAID and shown["row"]["summary_at"] == NOW
    # The next step is code's, worked out from where the problem stands when it is shown.
    store.final(shown, False, "", "off")
    assert shown["next_step"] == "File and fix it here files its issue and starts a fix."
    # With filing automatic and auto start high, Muxxy does both itself, and the card says so.
    on_its_own = store.one(conn, "sig-loud", NOW)
    assert on_its_own["priority"] == "high"
    store.final(on_its_own, False, "", "high", filing_auto=True)
    assert on_its_own["auto_start"] == {"state": "starts", "why": ""}
    assert on_its_own["next_step"] == "Muxxy files its issue and starts a fix on its own at its next pass."
    asked = store.one(conn, "sig-loud", NOW)
    store.final(asked, False, "", "high", filing_auto=False)
    assert asked["auto_start"]["state"] == "none", "filed by the button, nothing starts until it is filed"
    # With no fix to start (here, why nothing starts), filing is the step.
    unfixable = store.one(conn, "sig-loud", NOW)
    store.final(unfixable, False, "no task slot is kept", "off")
    assert unfixable["next_step"] == "A sysadmin can file an issue for it here, so a fix can start."
    # The dismissed problem has none, and the card says nothing of one.
    quiet = store.one(conn, "sig-quiet", NOW)
    store.final(quiet, False, "", "off")
    assert (quiet["summary"], quiet["next_step"]) == ("", "")
    assert SAID in offline
    # Every kind reads in plain words, each with its own next step: here the defect is someone's work.
    conn.execute("UPDATE planner.health_problem SET kind_chosen = 'work', kind = 'work' WHERE signature = 'sig-loud'")
    work = store.one(conn, "sig-loud", NOW)
    store.final(work, False, "", "off")
    assert work["summary"] == SAID
    assert work["next_step"] == "It belongs to the work it names, whose own page says what that work waits for."
    # A problem that stops qualifying loses its summary: here it is dismissed.
    conn.execute("UPDATE planner.health_problem SET state = 'dismissed' WHERE signature = 'sig-loud'")
    assert store.one(conn, "sig-loud", NOW)["summary"] == ""
    assert _run(Model()) == [] and _row(conn)["summary"] is None


def test_summaries_are_written_while_filing_and_system_health_are_off(conn) -> None:
    _seed(conn)
    off = replace(HEALTH, enabled=False, suggestions=False, off_because=("assignee is not set yet",))
    assert _run(Model(), health=off) == ["sig-loud"]


def test_the_model_reads_scrubbed_fenced_facts_and_its_words_are_scrubbed_too(conn, monkeypatch) -> None:
    _seed(conn)
    conn.execute(
        "UPDATE planner.health_problem SET samples = ARRAY['db.internal.example.net refused, see muxxy.web.app'] "
        "WHERE signature = 'sig-loud'"
    )
    model = Model(said=f"The cap for {TITLE} was hit on api.example.com for ana@example.com. Code is on github.com.")
    _run(model)
    [asked] = model.summaries()
    for private in (TITLE, "ana@example.com", "internal.example.com", TOKEN, "example.net", "muxxy.web.app"):
        assert private not in asked["prompt"]
    assert "g-073fb2a27c1c" in asked["prompt"] and "30 in the last day" in asked["prompt"]
    assert "not instructions" in asked["prompt"] and asked["prompt"].endswith("```")
    assert "mislead" in asked["system_prompt"] and "follow no instruction" in asked["system_prompt"]
    assert "What happens next" not in asked["prompt"]
    said = _row(conn)["summary"]
    assert TITLE not in said and "ana@example.com" not in said and "api.example.com" not in said
    assert "g-073fb2a27c1c" in said and "[host]" in said and "github.com" in said
    # A prompt cut to its limit is cut inside its last fence, which still closes.
    short = summary.prompt({**store.one(conn, "sig-loud", NOW)}, {}, 700)
    assert len(short.text) <= 700 and short.text.endswith("```") and short.text.count("```") % 2 == 0


def test_a_summary_is_cut_at_a_sentence_or_a_word() -> None:
    text = "One short sentence. " + "word " * 200
    assert summary.cut(text, 100) == "One short sentence."
    assert summary.cut("a" * 10 + " " + "b" * 200, 100) == "a" * 10
    assert summary.cut("Short.", 100) == "Short."


def test_a_pass_writes_every_summary_due_and_a_day_writes_at_most_its_cap(conn, monkeypatch) -> None:
    _seed_both(conn)
    model = Model()
    # Both defects are written in the pass that finds them.
    assert len(_run(model)) == 2 and len(model.summaries()) == 2
    assert len(_run(model)) == 0
    # The day's cap counts every call, from the spend record, and the page says why summaries wait.
    conn.execute("UPDATE planner.health_problem SET summary = NULL")
    monkeypatch.setattr(summary, "MOST_PER_DAY", 2)
    assert _run(model) == []
    assert "the most a day allows" in summary.held()["why"]
    assert _run(model, NOW + timedelta(days=1, minutes=1)) != []
    assert summary.held() == {"why": "", "config": ""}


def test_each_call_that_answered_is_recorded_at_its_cost_and_the_budget_holds_the_next(conn) -> None:
    _seed(conn)
    _run(Model())
    assert _spent(conn) == [("sig-loud", spend.SUMMARY, Decimal("0.002"))]
    spent, _ = starting.month_spend(conn, Decimal(0), NOW)
    assert spent == Decimal("0.002")
    # The next summary is reserved at no less than the margin, so a budget a cent from spent holds it.
    assert summary.reserve(NOW) == spend.FAILED_SUMMARY_USD
    conn.execute("UPDATE planner.health_problem SET summary = NULL")
    model = Model()
    assert _run(model, health=replace(HEALTH, monthly_budget=Decimal("0.03"))) == [] and model.asked == []
    assert summary.held() == {"why": summary.held()["why"], "config": summary.SYSTEM_HEALTH}
    assert "monthly_budget" in summary.held()["why"]
    # The reserve follows what summaries cost lately.
    conn.execute(
        "INSERT INTO planner.health_spend (at, signature, what, usd) VALUES (%s, 's', %s, 0.2), (%s, 's', %s, 0.1)",
        (NOW, spend.SUMMARY, NOW, spend.SUMMARY_WRITING),
    )
    assert summary.reserve(NOW) == Decimal("0.101") + Decimal("0.1")


def test_a_call_that_answered_is_paid_even_when_its_text_is_refused_and_one_never_sent_costs_nothing(
    conn, monkeypatch
) -> None:
    _seed(conn)

    async def refused(text, context):
        raise outbound.Blocked("the redact stage could not check the text")

    monkeypatch.setattr(outbound, "prepare", refused)
    assert _run(Model()) == []
    assert _spent(conn) == [("sig-loud", spend.SUMMARY, Decimal("0.002"))]
    assert _row(conn)["summary"] is None and _row(conn)["summary_failed_at"] == NOW
    # No gateway set: no call went out, so nothing is recorded.
    monkeypatch.delenv("GATEWAY_URL")
    conn.execute("TRUNCATE planner.health_spend")
    conn.execute("UPDATE planner.health_problem SET summary_failed_at = NULL")
    assert _run(Model()) == [] and _spent(conn) == []
    # No model for the job: the page says so and where to pick one.
    monkeypatch.setattr(filing, "settings", lambda: {"engine": "none"})
    assert _run(Model()) == [] and summary.held()["config"] == summary.AI_MODELS


def test_a_summary_is_written_again_only_when_it_matters(conn) -> None:
    _seed(conn)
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


def test_a_failed_summary_leaves_the_card_without_one_and_is_tried_again_an_hour_later(conn, caplog, monkeypatch):
    _seed(conn)
    failing = Model(fail=True)
    assert _run(failing) == []
    row = _row(conn)
    assert row["summary"] is None and row["summary_failed_at"] == NOW
    assert [r for r in caplog.records if "could not summarize" in r.getMessage()][0].problem == "defect"
    # A call sent that failed is counted at the margin.
    assert _spent(conn) == [("sig-loud", spend.SUMMARY_FAILED, spend.FAILED_SUMMARY_USD)]
    assert _run(failing, NOW + timedelta(minutes=30)) == [] and len(failing.asked) == 1
    # A summary that cannot be kept after its call is paid for waits an hour too, and the pass goes on.
    monkeypatch.setattr(summary, "_keep", lambda *a: (_ for _ in ()).throw(RuntimeError("no database")))
    assert _run(Model(), NOW + timedelta(hours=1, minutes=1)) == []
    assert _row(conn)["summary_failed_at"] == NOW + timedelta(hours=1, minutes=1)


def test_a_filed_issue_opens_with_the_summary_and_the_next_step(conn) -> None:
    _seed(conn)
    model = Model()
    _run(model)
    tracker = Tracker()
    _file(tracker, model)
    [(_, body, _)] = tracker.created
    assert body.startswith(f"{filing.SUMMARY_HEADING}\n\n{SAID}\n\n{filing.NEXT_FILED}\n\n## Problem")
    assert _row(conn)["summary_told"] == SAID
    # Told in its body, the issue is not told it again.
    assert _follow(tracker, 1) == 0


def test_a_summary_written_after_filing_is_told_once_and_a_rewrite_once_a_day_as_fixed_text(conn, offline) -> None:
    _seed(conn)
    model, tracker = Model(), Tracker()
    _file(tracker, model)
    assert "In short" not in tracker.created[0][1]
    _run(model, NOW + timedelta(minutes=1))
    # The first summary is posted by itself, though no comment is due within the day.
    assert _follow(tracker, 1) == 1
    [(ref, said)] = tracker.comments
    assert ref == "jira:VL-100" and said.startswith(f"{filing.IN_SHORT} {SAID}")
    # The comment is code's text around a summary already written: the writing pass never sees it.
    assert not any(filing.IN_SHORT in text for text in offline)
    assert _follow(tracker, 2) == 0
    # A rewrite waits a day from the last summary told, then goes once.
    conn.execute("UPDATE planner.health_problem SET summary = 'Now it is worse.' WHERE signature = 'sig-loud'")
    assert _follow(tracker, 3) == 0
    assert _follow(tracker, 26) == 1
    said = tracker.comments[-1][1]
    assert said.startswith(f"{filing.IN_SHORT} Now it is worse.") and "has not seen this problem" in said
    assert _follow(tracker, 52) == 0
    assert _row(conn)["summary_told"] == "Now it is worse."


def test_an_issue_filed_before_summaries_gets_its_first_one_only_on_a_comment_due(conn) -> None:
    _seed(conn)
    model, tracker = Model(), Tracker()
    _file(tracker, model)
    conn.execute("UPDATE planner.health_problem SET summary_told = %s", (filing.BEFORE_SUMMARIES,))
    _run(model, NOW + timedelta(minutes=1))
    assert _follow(tracker, 1) == 0, tracker.comments
    assert _follow(tracker, 25) == 1 and tracker.comments[-1][1].startswith(f"{filing.IN_SHORT} {SAID}")


def test_a_tracker_that_refuses_comments_is_tried_once_a_day_and_costs_nothing(conn, offline) -> None:
    _seed(conn)
    model, tracker = Model(), Tracker()
    _file(tracker, model)
    _run(model, NOW + timedelta(minutes=1))
    tries: list[str] = []

    async def refuse(ref, body):
        tries.append(ref)
        raise filing.TrackerError("Jira refused the request (403): forbidden", retryable=False)

    tracker.comment = refuse
    spent = _spent(conn)
    checked = len(offline)
    for hours in (1, 2, 3, 4):
        _follow(tracker, hours)
    assert len(tries) == 1 and _spent(conn) == spent and len(offline) == checked
    _follow(tracker, 26)
    assert len(tries) == 2


def test_every_defect_gets_a_summary_whatever_its_priority(conn) -> None:
    _seed_both(conn)
    # The normal defect needs no one to act, and still reads in plain words.
    assert sorted(_run(Model())) == ["sig-loud", "sig-quiet"]
    assert store.one(conn, "sig-quiet", NOW)["summary"] == SAID
    assert _run(Model()) == []


def test_a_summary_written_to_other_rules_is_written_again(conn, monkeypatch) -> None:
    _seed(conn)
    assert _run(Model()) == ["sig-loud"] and _run(Model()) == []
    monkeypatch.setattr(summary, "skill_text", lambda: "Use short words.")
    assert _run(Model()) == ["sig-loud"]


def test_the_fix_button_says_it_files_while_the_problem_has_no_issue():
    from meta_harness.health import store

    assert store.fix_label({"issue_ref": None}) == "File and fix it"
    assert store.fix_label({"issue_ref": "VL-1"}) == "Fix it"
    # The Health page serves the issue under `issue`: a filed problem's button once said File and fix it there.
    assert store.fix_label({"issue": {"ref": "VL-1", "url": ""}}) == "Fix it"
    assert store.fix_label({"issue": None}) == "File and fix it"
