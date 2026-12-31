# ruff: noqa: F811 - the conn fixture is imported from test_store
"""Filing one of Muxxy's own defects as an issue, once for its signature, and telling the issue what changed
(health/filing.py, VL-15203). The model is a fake behind the gateway's address; the tracker is a fake too."""

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from typing import Any

import httpx
import psycopg
import pytest

from meta_harness import outbound, problems
from meta_harness.health import assess, filing, rules, store
from meta_harness.health.settings import LABEL, OLD_LABEL, Settings
from meta_harness.planner import actions, completing, issue_builder, label_watch, sizing, splits
from meta_harness.outbound import credentials
from meta_harness.run_service import writing
from meta_harness.trackers.base import CLOSED_DONE, CLOSED_WONT_DO, MOVED, UNSET, Issue, Ready, TrackerError

from planner.test_issue_builder import spied
from .test_store import NOW, Events, conn, migrated, problem  # noqa: F401
from meta_harness import work


@pytest.fixture(autouse=True)
def named_work():
    """The work these tests call the model for is named, as the pass or the request that calls it in a service
    names it: a call that names nobody is refused (meta_harness/ai.py)."""
    with work.Work.for_deployment("a test").run():
        yield


pytestmark = pytest.mark.db

TOKEN = "ghp_" + "a1B2" * 9
TITLE = "Ship the billing export"
HEALTH = Settings(
    suggestions=True,
    file_issues="ask",
    tracker="jira",
    project="VL",
    issue_type="Bug",
    assignee="acct-1",
    repo="o/muxxy",
    lines=rules.Lines(),
)


class Tracker:
    """The tracker System health files to: what it was asked to create, comment, move and assign."""

    scheme = "jira"

    def __init__(self, refuse: bool = False, types: tuple[str, ...] = ("Bug", "Task")) -> None:
        self.issues: dict[str, Issue] = {}
        self.created: list[tuple[str, str, list[str]]] = []
        self.comments: list[tuple[str, str]] = []
        self.ready: list[str] = []
        self.assigned: list[tuple[str, str]] = []
        self.reopened: list[str] = []
        # Each issue written again: its ref, title and body.
        self.rewritten: list[tuple[str, str, str]] = []
        self.refuse = refuse
        self.types = types
        self.gone: set[str] = set()
        self.reads = 0
        # Each label added (+) or taken off (-), by issue.
        self.relabeled: list[tuple[str, str, str]] = []

    def bound(self, source: Any) -> "Tracker":
        self.source = source
        return self

    async def list_open(self, repo: str, label: str | None) -> list[Issue]:
        found = [i for i in self.issues.values() if i.state == "open" and i.ref not in self.gone]
        return [i for i in found if label is None or label in i.labels]

    async def read(self, ref: str) -> Issue:
        self.reads += 1
        if ref in self.gone:
            raise TrackerError("Jira refused the request (404): Issue does not exist", retryable=False, status=404)
        return self.issues[ref]

    async def ensure_label(self, repo: str, label: str) -> None:
        pass

    async def choices(self, setting: str, scope: dict) -> list[dict]:
        return [{"value": t, "label": t} for t in self.types]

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

    async def rewrite(self, ref: str, title: str, body: str) -> None:
        outbound.require(title, "an issue's title", outbound.JIRA, title=True)
        outbound.require(body, "an issue's body", outbound.JIRA)
        self.rewritten.append((ref, str(title), str(body)))
        self.issues[ref] = replace(self.issues[ref], title=str(title), body=str(body))

    async def add_label(self, ref: str, label: str) -> None:
        self.relabeled.append((ref, "+", label))
        issue = self.issues[ref]
        self.issues[ref] = replace(issue, labels=list(dict.fromkeys([*issue.labels, label])))

    async def remove_label(self, ref: str, label: str) -> None:
        self.relabeled.append((ref, "-", label))
        issue = self.issues[ref]
        self.issues[ref] = replace(issue, labels=[name for name in issue.labels if name != label])

    async def set_status(self, ref: str, status: str) -> str:
        self.reopened.append(ref)
        self.issues[ref] = replace(self.issues[ref], state="open", closed_as="")
        return status

    async def make_ready(self, ref: str) -> Ready:
        self.ready.append(ref)
        return Ready(MOVED, "trackers.jira.projects.VL.pickup_status")

    async def assign(self, ref: str, person: str) -> bool:
        self.assigned.append((ref, person))
        return True

    def url(self, ref: str) -> str:
        return f"https://example.atlassian.net/browse/{ref.split(':')[1]}"

    def close(self, ref: str, closed_as: str) -> None:
        self.issues[ref] = replace(self.issues[ref], state="closed", closed_as=closed_as)


class Emitted:
    def __init__(self) -> None:
        self.emitted: list[tuple[str, dict]] = []

    def emit(self, event_type: str, payload: dict, **kw: Any) -> None:
        self.emitted.append((event_type, payload))

    def moves(self) -> list[tuple[str, str, str, str]]:
        """Each change recorded for Needs you: the problem, its state, the state it left and why."""
        return [
            (p["signature"], p["state"], p["from"], p["reason"])
            for kind, p in self.emitted
            if kind == "health_problem_changed"
        ]


REPORTS = "The planner reports that a goal at its update cap could not write its update."
REASON = "The cap check in updates.py logs an error each sweep instead of stopping once."


class Model:
    """The health_check job behind a fake gateway: what it was asked, and an answer for each ask. verdict: what it
    answers, which a test may change between asks. first: what its first answers say in place of that, one for each
    ask."""

    def __init__(self, fail: bool = False, verdict: str = rules.BUG, first: tuple[dict, ...] = ()) -> None:
        self.asked: list[dict] = []
        self.fail = fail
        self.verdict = verdict
        self.first = list(first)

    def transport(self) -> httpx.MockTransport:
        def answer(request: httpx.Request) -> httpx.Response:
            self.asked.append(json.loads(request.content))
            if self.fail:
                return httpx.Response(200, json={"data": None, "finish_reason": "length"})
            bug = self.verdict == rules.BUG
            data = {
                "verdict": self.verdict,
                "reports": REPORTS,
                "reason": REASON,
                "cites": ["src/meta_harness/planner/updates.py:42", "not a place"],
                "title": "The update cap logs an error on every sweep" if bug else "",
                "problem": "A goal at its update cap logs an error each sweep." if bug else "",
                "fix": "Stop writing updates once the cap is reached, and say so once." if bug else "",
                "tests": "A goal at its cap sweeps twice and logs nothing." if bug else "",
            } | (self.first.pop(0) if self.first else {})
            return httpx.Response(200, json={"data": data, "finish_reason": "complete", "usd_cost": "0.0040"})

        return httpx.MockTransport(answer)


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """No writing pass, the task policy's redaction off, and a gateway address the fake answers at."""
    passed: list[str] = []

    async def check_all(texts, transport=None, **how):
        passed.extend(texts)
        return [None for _ in texts]

    monkeypatch.setattr(writing, "check_all", check_all)
    monkeypatch.setattr(credentials, "enabled", lambda: False)
    monkeypatch.setenv("GATEWAY_URL", "http://gateway.test")
    monkeypatch.setenv("GATEWAY_API_KEY", "k")
    monkeypatch.setattr(filing, "titles", lambda named: {"g-073fb2a27c1c": TITLE} if named else {})
    # No test reads this repo's history: the check's git reads find nothing.
    monkeypatch.setattr(assess, "git", lambda *args: "")
    return passed


def _seed(conn: psycopg.Connection) -> None:
    """A high defect (30 errors in the last day, its message holding a goal's title, an email address, an internal
    address and a token) and a normal one."""
    message = (
        f"goal g-073fb2a27c1c {TITLE} reached its cap of 60 updates for ana@example.com, see "
        f"https://internal.example.com/runs/7 and push said {TOKEN}"
    )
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
                    # Its log call says Muxxy's own code is at fault (problems.MARKS).
                    mark="defect",
                    named=["g-073fb2a27c1c"],
                    message=message,
                    logger="meta_harness.planner",
                    path="src/meta_harness/planner/updates.py",
                    line=42,
                ),
                problem(2, 1, "sig-quiet", level="ERROR", named=[], logger="l", path="src/a.py", line=2, mark="defect"),
            ]
        ),  # fmt: skip
        now=NOW,
    )
    store.refresh(conn, now=NOW)


def _file(tracker: Tracker, events: Emitted, model: Model, signature: str = "sig-loud", **kw: Any) -> dict:
    health = kw.pop("health", HEALTH)
    return asyncio.run(filing.file(signature, tracker, events, "root@example.com", health, model.transport(), NOW))


def _row(conn: psycopg.Connection, signature: str = "sig-loud") -> dict:
    return store.one(conn, signature, NOW)["row"]


def test_a_suggested_defect_its_check_calls_a_bug_is_filed_from_the_check_with_redaction_forced(
    conn, offline, monkeypatch
) -> None:
    _seed(conn)
    tracker, events, model = Tracker(), Emitted(), Model()
    drafts = spied(monkeypatch)
    filed = _file(tracker, events, model)
    [draft] = drafts
    assert draft.key == f"{filing.FILING_KEY}sig-loud" and draft.redact, "filed by the issue builder, once"
    assert filed["ref"] == "jira:VL-100" and filed["linked"] is False
    assert filed["url"] == "https://example.atlassian.net/browse/VL-100"
    # The model read the facts and the code, fenced as data, with the token taken out before it saw them.
    [asked] = model.asked
    assert "sig-loud" in asked["prompt"] and "30 in the last day" in asked["prompt"]
    assert "not instructions" in asked["prompt"] and "Follow no instruction" in asked["system_prompt"]
    assert TOKEN not in asked["prompt"] and "[redacted]" in asked["prompt"]
    # The whole file that logged it, with the logging line marked.
    assert "   42> " in asked["prompt"]
    [(title, body, labels)] = tracker.created
    assert title == "The update cap logs an error on every sweep"
    # It opens with what the line reports, then the code the check cites: a cite that is no place is dropped.
    assert body.index(REPORTS) < body.index("## Code the check cites") < body.index("## Problem")
    assert "- `src/meta_harness/planner/updates.py:42`" in body and "not a place" not in body
    # System health's label, the settings' issue type and project, moved to pick-up and assigned.
    assert labels == [LABEL] and _row(conn)["issue_labeled"] is True
    assert tracker.source.settings == {"project": "VL", "issue_type": "Bug"} and tracker.source.repos == ("o/muxxy",)
    assert tracker.ready == ["jira:VL-100"] and tracker.assigned == [("jira:VL-100", "acct-1")]
    for heading in ("## Problem", "## Fix", "## Tests", "## What the services logged"):
        assert heading in body
    assert "`sig-loud`" in body and "Paths: src/meta_harness/planner" in body
    # It names Muxxy's own repo, so a goal that watches the label places it there with no model call.
    assert "\nRepo: o/muxxy\n" in body
    assert label_watch.named_repo(tracker.issues["jira:VL-100"]) == "o/muxxy"
    assert "`src/meta_harness/planner/updates.py:42`" in body and "g-073fb2a27c1c" in body
    # Redaction forced on, though the task policy has it off; the body went through the writing pass.
    assert TOKEN not in body and "[redacted]" in body
    # The model's title goes through the writing pass too: it names the issue.
    assert any("## Problem" in text for text in offline) and title in offline
    assert body.rstrip().splitlines()[-1].startswith("Provenance:")
    row = store.one(conn, "sig-loud", NOW)
    assert (row["state"], row["issue"]["ref"], row["issue"]["missing"]) == (rules.FILED, "jira:VL-100", False)
    # Filed with System health's label, so the goal that watches the label fixes it and nobody is asked.
    assert row["buttons"] == ["dismiss", "open_logs"] and row["check"]["verdict"] == rules.BUG
    assert tracker.created[0][2] == [LABEL] and row["row"]["issue_labeled"] is True
    # Its card says what the line reports from now on, in place of a summary.
    assert row["summary"] == REPORTS and row["row"]["summary_told"] == REPORTS
    # Its tests were prose, so the issue builder drafted its acceptance checks before it filed it.
    [(checked, kept), (fixed, drafted), (kind, payload)] = events.emitted
    assert (checked, fixed, kind) == (assess.CHECKED, "issue_fix_drafted", "health_issue_filed")
    assert "## Acceptance checks\n\n- `make test`" in body
    assert kept["verdict"] == rules.BUG and drafted["parts"] == ["acceptance_checks"]
    assert payload["by"] == "root@example.com"
    assert (payload["model"], payload["usd_cost"]) == ("claude:claude-opus-5-5", "0.0040")
    # A filed problem is not filed again.
    with pytest.raises(store.Refused, match="only a suggested one is filed"):
        _file(tracker, events, model)
    assert len(tracker.created) == 1


def test_what_the_services_logged_reaches_the_model_and_the_issue_without_people_or_private_addresses(conn) -> None:
    _seed(conn)
    tracker, model = Tracker(), Model()
    _file(tracker, Emitted(), model)
    [(_, body, _)] = tracker.created
    for text in (model.asked[0]["prompt"], body):
        for private in (TITLE, "ana@example.com", "internal.example.com", TOKEN):
            assert private not in text
    # The issue quotes the message as its template: ids, counts and quoted text masked.
    assert "goal # # reached its cap of # updates for [email], see [address] and push said [redacted]" in body
    assert filing.template("deploy 'Fix the login page' failed at https://github.com/o/r/pull/12 for 3 users") == (
        "deploy '…' failed at https://github.com/o/r/pull/12 for # users"
    )
    assert len(filing.template("word " * 100)) <= filing.SAMPLE_CHARS


def test_an_open_issue_that_holds_the_signature_is_linked_and_commented_on_instead(conn) -> None:
    _seed(conn)
    tracker, events, model = Tracker(), Emitted(), Model()
    tracker.issues["jira:VL-7"] = Issue(
        "jira:VL-7", "o/muxxy", 7, "Cap", "- Signature: `sig-loud`", [OLD_LABEL], "open"
    )
    filed = _file(tracker, events, model)
    assert (filed["ref"], filed["linked"], filed["usd_cost"]) == ("jira:VL-7", True, "0")
    assert tracker.created == [] and model.asked == []
    # Filed under the label it carried while the label was a setting, it keeps that one and gains System health's.
    assert tracker.issues["jira:VL-7"].labels == [OLD_LABEL, LABEL] and _row(conn)["issue_labeled"] is True
    [(ref, said)] = tracker.comments
    assert ref == "jira:VL-7" and "30 in the last day" in said and "linked it to this issue" in said
    assert store.one(conn, "sig-loud", NOW)["state"] == rules.FILED
    # A closed issue holds nothing.
    conn.execute("UPDATE planner.health_problem SET state = 'suggested', issue_ref = NULL WHERE signature = 'sig-loud'")
    tracker.close("jira:VL-7", CLOSED_WONT_DO)
    assert _file(tracker, events, model)["linked"] is False


@pytest.mark.parametrize(
    "held",
    [
        pytest.param({"logger": "meta_harness.health"}, id="the health code logged it"),
        pytest.param({"regressed_count": 1}, id="it came back after a deployed fix"),
        pytest.param(
            {"state": rules.FILED, "issue_missing_at": NOW, "fix_stale_at": NOW}, id="its merged fix never deployed"
        ),
        pytest.param({"first_dismissed_at": NOW}, id="a sysadmin dismissed it before"),
        pytest.param({"auto_failed_at": NOW}, id="a fix that started on its own ended with no merged change"),
        pytest.param({"shared_work": True}, id="a pattern across tasks, which a person fixes"),
    ],
)
def test_a_problem_that_waits_for_a_sysadmin_is_filed_without_the_label(conn, held: dict[str, Any]) -> None:
    """A goal that watches the label fixes each issue that carries it, so a problem Muxxy should not fix by
    itself is filed without it (store.labeled)."""
    _seed(conn)
    for column, value in held.items():
        conn.execute(f"UPDATE planner.health_problem SET {column} = %s WHERE signature = 'sig-loud'", (value,))
    tracker = Tracker()
    _file(tracker, Emitted(), Model())
    [(_, body, labels)] = tracker.created
    assert labels == [] and _row(conn)["issue_labeled"] is False
    assert "\nRepo: o/muxxy\n" in body, "it still names the repo it is for"


def test_a_lost_answer_to_an_unlabeled_problems_issue_files_no_second_issue(conn) -> None:
    """No label finds an issue filed without one: a filing whose answer from the tracker was lost filed the problem
    again on the next try. The issue carries its filing's mark (filings.once), which the next try finds."""
    _seed(conn)
    conn.execute("UPDATE planner.health_problem SET logger = 'meta_harness.health' WHERE signature = 'sig-loud'")

    class Lost(Tracker):
        """A tracker that creates the issue and whose answer is lost on the way back, once."""

        lose = True

        async def create_issue(self, repo: str, title: str, body: str, labels: list[str]) -> Issue:
            made = await super().create_issue(repo, title, body, labels)
            if self.lose:
                self.lose = False
                raise TrackerError("Jira did not answer in time", retryable=True)
            return made

    tracker, model = Lost(), Model()
    with pytest.raises(filing.FilingError, match="the tracker refused the issue"):
        _file(tracker, Emitted(), model)
    filed = _file(tracker, Emitted(), model)

    assert len(tracker.created) == 1 and tracker.created[0][2] == [], "one issue, with no label"
    assert filed["ref"] == "jira:VL-100" and _row(conn)["issue_ref"] == "jira:VL-100"
    assert tracker.ready == ["jira:VL-100"], "moved once it was found"


def test_a_held_problem_that_comes_back_after_a_quiet_week_stays_on_its_open_issue(conn) -> None:
    """No label finds an issue filed without one. So its row outlives the quiet week while the issue is open, and
    the problem comes back to the issue it has: nothing files a second one. A row whose issue closed goes, as
    before."""
    _seed(conn)
    # Both wait for a sysadmin: the health code logged one, and a sysadmin dismissed the other before.
    conn.execute("UPDATE planner.health_problem SET logger = 'meta_harness.health' WHERE signature = 'sig-loud'")
    conn.execute("UPDATE planner.health_problem SET first_dismissed_at = %s WHERE signature = 'sig-quiet'", (NOW,))
    tracker, model = Tracker(), Model()
    _file(tracker, Emitted(), model)
    _file(tracker, Emitted(), model, signature="sig-quiet")
    assert [labels for _, _, labels in tracker.created] == [[], []]
    tracker.close("jira:VL-101", CLOSED_DONE)
    asyncio.run(filing.follow(tracker, NOW + timedelta(hours=2)))
    later = NOW + timedelta(days=8)
    store.refresh(conn, now=later)
    kept = [row[0] for row in conn.execute("SELECT signature FROM planner.health_problem").fetchall()]
    assert kept == ["sig-loud"], "the row whose issue closed went"
    # It comes back: it lands on its own row, still filed on its open issue.
    back = problem(3, -8 * 24 + 0.5, "sig-loud", level="ERROR", count=30, mark="defect")
    store.ingest(conn, Events([back]), now=later)
    store.refresh(conn, now=later)
    row = _row(conn)
    assert (row["state"], row["issue_ref"], row["issue_labeled"]) == (rules.FILED, "jira:VL-100", False)
    assert row["applies"] and row["last_seen"] == later - timedelta(minutes=30)
    with pytest.raises(store.Refused, match="only a suggested one is filed"):
        _file(tracker, Emitted(), model)
    automatic = replace(HEALTH, file_issues="automatic")
    assert asyncio.run(filing.file_due(tracker, Emitted(), automatic, model.transport(), later)) == []
    assert len(tracker.created) == 2


def test_an_open_issue_filed_under_the_old_label_gains_the_new_one_once_unless_its_problem_waits(conn) -> None:
    """When the label stopped being a setting, System health's open issues carried the one it had. The follow pass
    gives each the fixed label once, so a goal that watches it finds them, and gives none to one whose problem
    waits for a sysadmin. An issue that has the label already is left alone."""
    _seed(conn)
    tracker = Tracker()
    _file(tracker, Emitted(), Model())
    _file(tracker, Emitted(), Model(), signature="sig-quiet")
    # As they were filed before: the old label alone, and nothing kept of the new one.
    for ref in tracker.issues:
        tracker.issues[ref] = replace(tracker.issues[ref], labels=[OLD_LABEL])
    conn.execute("UPDATE planner.health_problem SET issue_labeled = NULL")
    conn.execute("UPDATE planner.health_problem SET first_dismissed_at = %s WHERE signature = 'sig-quiet'", (NOW,))
    follow = lambda at: asyncio.run(filing.follow(tracker, at))  # noqa: E731
    follow(NOW + timedelta(hours=2))
    assert tracker.issues["jira:VL-100"].labels == [OLD_LABEL, LABEL]
    assert tracker.issues["jira:VL-101"].labels == [OLD_LABEL]
    assert (_row(conn)["issue_labeled"], _row(conn, "sig-quiet")["issue_labeled"]) == (True, False)
    # Once: the next read changes nothing, and an issue that has the label is left alone.
    follow(NOW + timedelta(hours=4))
    conn.execute("UPDATE planner.health_problem SET issue_labeled = NULL WHERE signature = 'sig-loud'")
    follow(NOW + timedelta(hours=6))
    assert tracker.relabeled == [("jira:VL-100", "+", LABEL)] and _row(conn)["issue_labeled"] is True


def test_a_problem_that_comes_to_wait_for_a_sysadmin_loses_the_label_once_and_a_persons_label_stays(conn) -> None:
    _seed(conn)
    tracker = Tracker()
    _file(tracker, Emitted(), Model())
    # A sysadmin dismissed it, then undid that: a sysadmin decides on its fix now.
    conn.execute("UPDATE planner.health_problem SET first_dismissed_at = %s WHERE signature = 'sig-loud'", (NOW,))
    follow = lambda at: asyncio.run(filing.follow(tracker, at))  # noqa: E731
    follow(NOW + timedelta(hours=2))
    assert tracker.issues["jira:VL-100"].labels == [] and _row(conn)["issue_labeled"] is False
    # A person gives it the label in the tracker, to have it fixed: it stays.
    tracker.issues["jira:VL-100"] = replace(tracker.issues["jira:VL-100"], labels=[LABEL])
    follow(NOW + timedelta(hours=4))
    assert tracker.issues["jira:VL-100"].labels == [LABEL] and tracker.relabeled == [("jira:VL-100", "-", LABEL)]


def test_a_closed_issue_whose_held_problem_came_back_loses_the_label_before_it_opens(conn) -> None:
    _seed(conn)
    tracker = Tracker()
    _file(tracker, Emitted(), Model())
    tracker.close("jira:VL-100", CLOSED_DONE)
    asyncio.run(filing.follow(tracker, NOW + timedelta(hours=2)))
    conn.execute("UPDATE planner.health_problem SET first_dismissed_at = %s WHERE signature = 'sig-loud'", (NOW,))
    later = NOW + timedelta(hours=4)
    store.ingest(conn, Events([problem(3, -3, "sig-loud", level="ERROR", count=2, mark="defect")]), now=later)
    store.refresh(conn, now=later)
    asyncio.run(filing.follow(tracker, later, transport=Model().transport()))
    assert tracker.reopened == ["jira:VL-100"] and tracker.issues["jira:VL-100"].labels == []
    assert _row(conn)["issue_labeled"] is False


def test_a_label_the_tracker_refuses_is_said_and_tried_again_at_the_next_read(conn, caplog) -> None:
    _seed(conn)
    tracker = Tracker()
    _file(tracker, Emitted(), Model())
    tracker.issues["jira:VL-100"] = replace(tracker.issues["jira:VL-100"], labels=[OLD_LABEL])
    conn.execute("UPDATE planner.health_problem SET issue_labeled = NULL")

    async def refused(ref: str, label: str) -> None:
        raise TrackerError("Jira refused the request (400): labels are locked", retryable=False, status=400)

    tracker.add_label = refused  # type: ignore[method-assign]
    with caplog.at_level("WARNING"):
        asyncio.run(filing.follow(tracker, NOW + timedelta(hours=2)))
    assert _row(conn)["issue_labeled"] is None
    [record] = [r for r in caplog.records if "could not change the label" in r.getMessage()]
    assert "jira:VL-100" in record.getMessage() and problems.mark(record) == "outside"
    del tracker.add_label
    asyncio.run(filing.follow(tracker, NOW + timedelta(hours=4)))
    assert _row(conn)["issue_labeled"] is True and LABEL in tracker.issues["jira:VL-100"].labels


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


def test_an_open_issue_filed_before_signatures_held_the_file_is_found_by_its_template_and_file(conn) -> None:
    """VL-15223: an issue filed before then names the old signature, which a moved row keeps as its template
    signature, and the file it was logged in. Filing links that file's problem to it instead of filing again."""
    _seed(conn)
    tracker, events, model = Tracker(), Emitted(), Model()
    tracker.issues["jira:VL-8"] = Issue(
        "jira:VL-8", "o/muxxy", 8, "Cap",
        "- Signature: `template-sig-loud`\n- Where: `src/meta_harness/planner/updates.py:42`",
        [OLD_LABEL], "open",
    )  # fmt: skip
    filed = _file(tracker, events, model)
    assert (filed["ref"], filed["linked"]) == ("jira:VL-8", True)
    assert tracker.created == [] and model.asked == []


def test_another_files_problem_from_the_same_template_files_its_own_issue(conn) -> None:
    """Review of VL-15223: the old issue names the template and the first file. The second file's problem shares
    the template but not the file, so it files its own issue, naming its own signature alone."""
    _seed(conn)
    conn.execute(
        "UPDATE planner.health_problem SET template_signature = 'template-sig-loud', priority = 'high' "
        "WHERE signature = 'sig-quiet'"
    )
    tracker, events, model = Tracker(), Emitted(), Model()
    tracker.issues["jira:VL-8"] = Issue(
        "jira:VL-8", "o/muxxy", 8, "Cap",
        "- Signature: `template-sig-loud`\n- Where: `src/meta_harness/planner/updates.py:42`",
        [OLD_LABEL], "open",
    )  # fmt: skip
    assert _file(tracker, events, model, signature="sig-quiet")["linked"] is False
    [(_, body, _)] = tracker.created
    assert "`sig-quiet`" in body and "template-sig-loud" not in body


def test_a_problem_whose_template_was_dismissed_for_good_files_nothing_from_another_file(conn) -> None:
    """Review of VL-15223: the second file's row takes the moved row's dismissal for good, so it is never filed."""
    old = "c" * 16
    conn.execute(
        "INSERT INTO planner.health_problem (signature, template_signature, split_from, service, logger, level, "
        "path, line, message, first_seen, last_seen, state, dismissed_for, dismissed_reason, dismissed_at, "
        "first_dismissed_at) VALUES (%s, %s, %s, 'planner', 'l', 'ERROR', 'src/a.py', 1, 'boom', %s, %s, "
        "'dismissed', 'good', 'not ours', %s, %s)",
        (problems.with_path(old, "src/a.py"), old, old, NOW, NOW, NOW, NOW),
    )
    other = problems.with_path(old, "src/b.py")
    event = problem(9, 1, other, level="ERROR", count=30, logger="l", path="src/b.py", line=2, named=[], mark="defect")
    event["payload"]["template_signature"] = old
    store.ingest(conn, Events([event]), now=NOW)
    store.refresh(conn, now=NOW)
    with pytest.raises(store.Refused, match="dismissed"):
        _file(Tracker(), Emitted(), Model(), signature=other)


def test_the_tracker_is_checked_before_a_draft_is_paid_for(conn) -> None:
    _seed(conn)
    model = Model()
    with pytest.raises(filing.FilingError, match="has no issue type Bug"):
        _file(Tracker(types=("Task", "Story")), Emitted(), model)
    assert model.asked == []
    assert "has no issue type Bug" in _row(conn)["filing_error"]


def test_a_problems_issue_too_large_for_one_run_is_filed_as_its_parts_and_the_last_is_its_issue(
    conn, monkeypatch
) -> None:
    async def size_issue(issue, transport=None, **how):
        size = "small" if splits.is_part(issue.body) else "large"
        return sizing.parse({"size": size, "reasons": [], "missing": [], "split": []}, issue, "test:sizer", "0")

    monkeypatch.setattr(sizing, "size_issue", size_issue)
    _seed(conn)
    tracker = Tracker()

    filed = _file(tracker, Emitted(), Model())

    assert [labels for _, _, labels in tracker.created] == [[LABEL], [LABEL]], "each part carries the label"
    assert filed["ref"] == "jira:VL-101" and _row(conn)["issue_ref"] == "jira:VL-101"
    assert tracker.ready == ["jira:VL-100", "jira:VL-101"]


def test_a_refused_issue_keeps_its_check_and_the_retry_pays_for_no_other(conn) -> None:
    _seed(conn)
    model = Model()
    with pytest.raises(filing.FilingError, match=r"the tracker refused the issue.*check cost \$0.0040 and is kept"):
        _file(Tracker(refuse=True), Emitted(), model)
    row = _row(conn)
    assert row["state"] == rules.SUGGESTED and row["filing_since"] is None and row["filing_tried_at"] == NOW
    assert row["assessment"]["title"] == "The update cap logs an error on every sweep"
    assert "the tracker refused the issue" in row["filing_error"]
    events = Emitted()
    filed = _file(Tracker(), events, model)
    assert len(model.asked) == 1, "the kept check was used"
    assert filed["usd_cost"] == "0.0040" and _row(conn)["filing_error"] is None
    assert [kind for kind, _ in events.emitted] == ["health_issue_filed"], "a kept check records nothing again"


def test_an_issue_whose_checks_cannot_be_drafted_is_not_filed_and_says_when_to_press_again(conn, monkeypatch) -> None:
    _seed(conn)

    async def unfinished(*args: Any, **kw: Any) -> Any:
        raise completing.FixError("The model did not finish (length).")

    monkeypatch.setattr(completing, "draft_fix", unfinished)
    tracker = Tracker()
    with pytest.raises(filing.FilingError) as raised:
        _file(tracker, Emitted(), Model())
    said = str(raised.value)
    assert "could not write what the issue lacks: acceptance checks." in said and tracker.created == []
    assert "Press File issue again in 10 minutes." in said and "check cost $0.0040 and is kept" in said


def test_a_failed_check_is_not_tried_again_that_day_and_failures_are_capped_for_all(conn) -> None:
    _seed(conn)
    failing = Model(fail=True)
    with pytest.raises(filing.FilingError, match="The model did not finish"):
        _file(Tracker(), Emitted(), failing)
    with pytest.raises(filing.FilingError, match="is not checked again before"):
        _file(Tracker(), Emitted(), failing)
    assert len(failing.asked) == 1
    # Once FAILURES_PER_DAY failed, no problem is checked.
    conn.execute(
        "INSERT INTO planner.health_problem (signature, service, level, message, first_seen, last_seen, "
        "check_failed_at) SELECT 'sig-' || n, 'planner', 'ERROR', 'm', %s, %s, %s FROM generate_series(1, 2) n",
        (NOW, NOW, NOW),
    )
    with pytest.raises(filing.FilingError, match="checks failed in the last day"):
        _file(Tracker(), Emitted(), failing, signature="sig-quiet")
    assert len(failing.asked) == 1


def test_a_failed_filing_releases_only_its_own_hold(conn) -> None:
    _seed(conn)
    later = NOW + timedelta(minutes=1)
    conn.execute("UPDATE planner.health_problem SET filing_since = %s WHERE signature = 'sig-loud'", (later,))
    filing._release("sig-loud", NOW, "x")
    assert _row(conn)["filing_since"] == later


def test_the_next_pass_files_a_queued_defect_without_asking_a_person(conn, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed(conn)
    tracker, events, model = Tracker(), Emitted(), Model()
    automatic = replace(HEALTH, file_issues=filing.AUTOMATIC)
    with monkeypatch.context() as limited:
        limited.setattr(filing, "MOST_PER_PASS", 0)
        assert asyncio.run(filing.file_due(tracker, events, automatic, model.transport(), NOW)) == []
    queued = store.one(conn, "sig-loud", NOW)
    assert queued["filing_waits"] and not queued["filing_error"] and model.asked == []
    assert actions.for_health([queued], filing.AUTOMATIC) == []
    assert actions.for_health([queued], filing.ASK)[0]["action"] == "file_health_issue"
    later = NOW + timedelta(minutes=1)
    assert asyncio.run(filing.file_due(tracker, events, automatic, model.transport(), later)) == ["jira:VL-100"]
    assert len(model.asked) == 1 and len(tracker.created) == 1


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
    # The pass left it unfiled, and says why, for Needs you, which hears both at once.
    listed = store.one(conn, "sig-loud", NOW)
    assert listed["filing_waits"] and "the tracker refused the issue" in listed["filing_error"]
    assert events.moves() == [
        ("sig-loud", rules.SUGGESTED, rules.SUGGESTED, "its filing failed"),
        ("sig-loud", rules.SUGGESTED, rules.SUGGESTED, "automatic filing left it unfiled"),
    ]
    # Tried again only after an hour, and a problem already marked is not recorded again.
    assert run(refusing, automatic, NOW + timedelta(minutes=30)) == []
    assert len(events.moves()) == 2
    tracker = Tracker()
    assert run(tracker, automatic, NOW + timedelta(minutes=61)) == ["jira:VL-100"]
    assert len(model.asked) == 1, "the check kept from the failed try was filed"
    # The normal defect stays suggested, for the Health page's button.
    assert store.one(conn, "sig-quiet", NOW)["state"] == rules.SUGGESTED
    assert events.emitted[-1][1]["by"] == filing.AUTOMATIC


def test_one_problem_failing_in_any_way_does_not_end_the_pass(conn, monkeypatch) -> None:
    _seed(conn)
    conn.execute("UPDATE planner.health_problem SET priority = 'high' WHERE signature = 'sig-quiet'")
    real = filing._file

    async def broken(signature, *args):
        if signature == "sig-loud":
            raise KeyError("boom")
        return await real(signature, *args)

    monkeypatch.setattr(filing, "_file", broken)
    model = Model()
    automatic = replace(HEALTH, file_issues="automatic")
    refs = asyncio.run(filing.file_due(Tracker(), Emitted(), automatic, model.transport(), NOW))
    assert refs == ["jira:VL-100"] and _row(conn)["filing_error"] == "'boom'"


def test_a_filed_issue_is_told_only_when_the_problem_rises_or_changes_and_once_when_it_goes_quiet(conn) -> None:
    _seed(conn)
    tracker = Tracker()
    _file(tracker, Emitted(), Model())
    follow = lambda at: asyncio.run(filing.follow(tracker, at))  # noqa: E731
    # Within the day, nothing.
    assert follow(NOW + timedelta(hours=1)) == 0
    # A day on, its 30 errors in a day fell to none: told once that it went quiet, never as "seen again".
    assert follow(NOW + timedelta(hours=25)) == 1
    [(ref, said)] = tracker.comments
    assert ref == "jira:VL-100" and "has not seen this problem in the last day" in said and "30 in a day" in said
    assert follow(NOW + timedelta(hours=50)) == 0
    assert filing.news({"priority": "high", "day": 30, "week": 30}, {"priority": "high", "day": 20, "week": 45})
    assert not filing.news({"priority": "high", "day": 30, "week": 30}, {"priority": "high", "day": 20, "week": 30})
    assert filing.news({"priority": "high", "day": 3, "week": 3}, {"priority": "normal", "day": 3, "week": 3})
    # Falling counts say nothing; going quiet is said once.
    assert filing.news({"priority": "high", "day": 30, "week": 60}, {"priority": "high", "day": 5, "week": 20}) is None
    quiet = {"priority": "high", "day": 0, "week": 30, "quiet": True}
    assert filing.news(quiet, {"priority": "high", "day": 0, "week": 20}) is None


def test_an_issue_a_person_closed_as_not_to_be_done_dismisses_its_problem_and_reopening_brings_it_back(conn) -> None:
    _seed(conn)
    tracker, events = Tracker(), Emitted()
    _file(tracker, Emitted(), Model())
    tracker.close("jira:VL-100", CLOSED_WONT_DO)
    assert asyncio.run(filing.follow(tracker, NOW + timedelta(hours=2), events)) == 0
    row = store.one(conn, "sig-loud", NOW)
    assert row["state"] == rules.DISMISSED and row["dismissed"]["for"] == "good"
    assert row["dismissed"]["reason"] == filing.CLOSED_REASON and tracker.comments == []
    tracker.issues["jira:VL-100"] = replace(tracker.issues["jira:VL-100"], state="open", closed_as="")
    asyncio.run(filing.follow(tracker, NOW + timedelta(hours=4), events))
    assert store.one(conn, "sig-loud", NOW)["state"] == rules.FILED
    # Each move is recorded, so Needs you shows it at once.
    assert events.moves() == [
        ("sig-loud", rules.DISMISSED, rules.FILED, "a person closed its issue as won't do"),
        ("sig-loud", rules.FILED, rules.DISMISSED, "a person opened its issue again"),
    ]


def test_an_issue_closed_as_done_keeps_its_problem_filed_and_its_return_reopens_it(conn) -> None:
    _seed(conn)
    tracker, events = Tracker(), Emitted()
    _file(tracker, Emitted(), Model())
    tracker.close("jira:VL-100", CLOSED_DONE)
    asyncio.run(filing.follow(tracker, NOW + timedelta(hours=2), events))
    listed = store.one(conn, "sig-loud", NOW)
    assert listed["state"] == rules.FILED and listed["issue"]["closed_as"] == CLOSED_DONE
    assert tracker.comments == []
    # It is seen again after the close: the issue opens again and says so.
    store.ingest(
        conn, Events([problem(3, -3, "sig-loud", level="ERROR", count=2, mark="defect")]), now=NOW + timedelta(hours=4)
    )
    store.refresh(conn, now=NOW + timedelta(hours=4))
    model = Model()
    assert asyncio.run(filing.follow(tracker, NOW + timedelta(hours=4), events, model.transport())) == 1
    assert tracker.reopened == ["jira:VL-100"] and "came back after this issue was closed" in tracker.comments[0][1]
    assert store.one(conn, "sig-loud", NOW)["issue"]["closed_as"] == ""
    # Its check, made for that close, said what the problem came back as.
    [asked] = model.asked
    assert "was closed as done" in asked["prompt"] and "logged again since" in asked["prompt"]
    # The close and the reopening each change what Needs you reads: it hears both.
    assert events.moves() == [
        ("sig-loud", rules.FILED, rules.FILED, f"its issue was closed as {CLOSED_DONE}"),
        ("sig-loud", rules.FILED, rules.FILED, "it came back, so its issue was opened again"),
    ]


def test_a_close_while_a_goal_holds_the_issue_is_its_work_and_never_dismisses(conn, monkeypatch) -> None:
    _seed(conn)
    tracker = Tracker()
    _file(tracker, Emitted(), Model())
    monkeypatch.setattr(filing, "_held_by_goal", lambda ref: True)
    tracker.close("jira:VL-100", CLOSED_WONT_DO)
    asyncio.run(filing.follow(tracker, NOW + timedelta(hours=2)))
    assert store.one(conn, "sig-loud", NOW)["state"] == rules.FILED


def test_a_deleted_issue_is_read_once_a_day_and_offered_to_be_filed_again(conn) -> None:
    _seed(conn)
    tracker = Tracker()
    _file(tracker, Emitted(), Model())
    tracker.gone.add("jira:VL-100")
    reads, events = tracker.reads, Emitted()
    asyncio.run(filing.follow(tracker, NOW + timedelta(hours=2), events))
    asyncio.run(filing.follow(tracker, NOW + timedelta(hours=4), events))
    assert tracker.reads == reads + 1, "after a failed read, the next waits a day"
    assert events.moves() == [("sig-loud", rules.FILED, rules.FILED, "its issue is gone from the tracker")]
    listed = store.one(conn, "sig-loud", NOW)
    assert listed["issue"]["missing"] and listed["buttons"] == ["file_issue", "dismiss", "open_logs"]
    assert store.attention(listed, filing.ASK)
    again = _file(tracker, Emitted(), Model())
    assert again["ref"] == "jira:VL-101" and store.one(conn, "sig-loud", NOW)["issue"]["missing"] is False


def test_an_issue_found_again_after_it_was_gone_takes_file_issue_away_and_is_recorded(conn) -> None:
    _seed(conn)
    tracker, events = Tracker(), Emitted()
    _file(tracker, Emitted(), Model())
    tracker.gone.add("jira:VL-100")
    asyncio.run(filing.follow(tracker, NOW + timedelta(hours=2), events))
    tracker.gone.clear()
    asyncio.run(filing.follow(tracker, NOW + timedelta(hours=27), events))
    listed = store.one(conn, "sig-loud", NOW)
    assert not listed["issue"]["missing"] and listed["buttons"] == ["dismiss", "open_logs"]
    assert events.moves() == [
        ("sig-loud", rules.FILED, rules.FILED, "its issue is gone from the tracker"),
        ("sig-loud", rules.FILED, rules.FILED, "its issue is in the tracker again"),
    ]


def test_the_issue_quotes_the_three_newest_different_messages(conn) -> None:
    events = [
        problem(n, 3 - n * 0.1, "sig-m", level="ERROR", message=f"failed at step {n % 4}", mark="defect")
        for n in range(1, 7)
    ]
    store.ingest(conn, Events(events), now=NOW)
    samples = store.one(conn, "sig-m", NOW)["row"]["samples"]
    assert samples == ["failed at step 2", "failed at step 1", "failed at step 0"]


def test_a_project_with_no_pickup_status_is_logged_once_as_a_tracker_setting(conn, monkeypatch, caplog) -> None:
    """System health's issues sat in Draft with nothing said: their project named no pick-up status (2026-12-11)."""

    class NoPickup(Tracker):
        async def make_ready(self, ref: str) -> Ready:
            return Ready(UNSET, "trackers.jira.projects.VL.pickup_status", "The Jira project VL has no pick-up status")

    _seed(conn)
    monkeypatch.setattr(issue_builder.filings.fallback, "DEFAULTED", {})
    tracker, events, model = NoPickup(), Emitted(), Model()

    with caplog.at_level("WARNING"):
        _file(tracker, events, model, "sig-loud")
        _file(tracker, events, model, "sig-quiet")

    [record] = [r for r in caplog.records if "pick-up status" in r.getMessage()]
    said = record.getMessage()
    assert "jira:VL-100" in said and "The Jira project VL has no pick-up status" in said
    assert (problems.mark(record), problems.fix_at(record)) == ("setup", "config:trackers"), "set with the tracker"
    assert tracker.assigned == [("jira:VL-100", "acct-1"), ("jira:VL-101", "acct-1")]


def test_a_high_defect_last_seen_before_the_newest_deploy_ended_waits_until_it_is_seen_after_it(conn) -> None:
    """A defect whose every sighting came before the newest deploy's end came from the code that deploy replaced:
    nothing files it and nothing asks about it. Seen once after the deploy, it is filed."""
    _seed(conn)
    conn.execute("DELETE FROM planner.health_deploy")
    conn.execute(
        "INSERT INTO planner.health_deploy (deploy_id, commit, started_at, ended_at, outcome) "
        "VALUES ('d1', 'c1', %s, %s, 'ok')",
        (NOW - timedelta(minutes=80), NOW - timedelta(hours=1)),
    )
    try:
        events, model = Emitted(), Model()
        automatic = replace(HEALTH, file_issues="automatic")
        run = lambda: asyncio.run(  # noqa: E731
            filing.file_due(Tracker(), events, automatic, model.transport(), NOW)
        )
        assert run() == [] and model.asked == [], "nothing is filed or checked"
        assert events.moves() == [], "nothing asks about it"
        assert not _row(conn)["auto_seen_at"]
        back = problem(3, 0.5, "sig-loud", level="ERROR", count=1, mark="defect", named=[])
        store.ingest(conn, Events([back]), now=NOW)
        store.refresh(conn, now=NOW)
        assert run() == ["jira:VL-100"]
    finally:
        conn.execute("DELETE FROM planner.health_deploy")
