# ruff: noqa: F811 - the conn fixture is imported from test_store
"""System health checks what a log line reports, from the code, before it files a problem or opens its closed
issue again (health/assess.py). The model and the tracker are fakes, and no test reads this repo's history."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from meta_harness import ai, problems
from meta_harness.health import assess, filing, moves, rules, store, verifying
from meta_harness.planner import actions
from meta_harness.trackers.base import CLOSED_DONE

from . import test_verifying as fixes
from .test_filing import (  # noqa: F401
    HEALTH,
    REASON,
    REPORTS,
    Emitted,
    Model,
    Tracker,
    _file,
    _row,
    _seed,
    named_work,
    offline,
)
from .test_store import NOW, Events, conn, migrated, problem  # noqa: F401

pytestmark = pytest.mark.db

AUTOMATIC = replace(HEALTH, file_issues="automatic")
UPDATES = "src/meta_harness/planner/updates.py"
ROUTES = [("/v1/needs", 2), ("/v1/goals/g-073fb2a27c1c", 1), ("/v1/overview", 3), ("/v1/overview", 5)]


def _due(tracker: Tracker, events: Emitted, model: Model, hours: float = 0) -> list[str]:
    return asyncio.run(filing.file_due(tracker, events, AUTOMATIC, model.transport(), NOW + timedelta(hours=hours)))


def _seen(conn, position: int, hours: float, count: int) -> None:
    """More of the loud defect, `hours` after NOW."""
    at = NOW + timedelta(hours=hours)
    back = problem(position, -hours, "sig-loud", level="ERROR", count=count, mark="defect")
    store.ingest(conn, Events([back]), now=at + timedelta(minutes=5))


def _slow(conn) -> None:
    """One problem whose lines name three routes, as the edge's slow-read warning did when every page shared one
    logger. Each page now has a logger of its own (edge/slow.py), but a problem's lines can still take several
    shapes, and the check must read each of them."""
    events = [
        problem(
            10 + n, 3 - n * 0.1, "sig-slow", level="WARNING", mark="defect", logger="meta_harness.edge",
            path="src/meta_harness/edge/slow.py", line=57, named=[], count=count,
            message=f"Reads of {route} ran over 2.0s: {count} since the last warning, the slowest took {n}.21s",
        )
        for n, (route, count) in enumerate(ROUTES)
    ]  # fmt: skip
    store.ingest(conn, Events(events), now=NOW)
    store.refresh(conn, now=NOW)


def test_a_messages_shape_folds_its_numbers_and_ids_and_keeps_its_words():
    said = "Reads of /v1/goals/g-073fb2a27c1c ran over 2.0s: 5 since the last warning, the slowest took 3.21s"
    assert store.shape(said) == "Reads of /v1/goals/# ran over #: # since the last warning, the slowest took #"
    # A word that holds a letter stays whole, a file's line with it.
    assert store.shape("run 1a2b3c4d5e failed at src/a.py:12, 30% done") == "run # failed at src/a.py:12, # done"
    assert store.shape("v2 of /v1/overview  is up") == "v2 of /v1/overview is up"


def test_the_check_sees_the_routes_unmasked_and_every_shape_of_the_week_with_its_count(conn) -> None:
    _slow(conn)
    model = Model()

    _file(Tracker(), Emitted(), model, signature="sig-slow")

    [asked] = model.asked
    assert "Reads of /v1/overview ran over 2.0s: 5 since the last warning" in asked["prompt"]
    shapes = asked["prompt"].split("each after its count")[1].split("The file that logged it")[0]
    took = "ran over #: # since the last warning, the slowest took #"
    for count, route in ((8, "/v1/overview"), (2, "/v1/needs"), (1, "/v1/goals/#")):
        assert f"{count:>6}  Reads of {route} {took}" in shapes
    # The most logged first.
    assert shapes.index("/v1/overview") < shapes.index("/v1/needs") < shapes.index("/v1/goals/#")


def test_the_public_issue_keeps_routes_and_code_paths_and_masks_every_other_word_with_a_digit(conn) -> None:
    assert filing.template("Reads of /v1/overview ran over 2.0s: 5 since the last warning, at slow.py:57.") == (
        "Reads of /v1/overview ran over # # since the last warning, at slow.py:57."
    )
    assert filing.template("task t-0123456789ab failed in src/meta_harness/edge/slow.py:57 after 3 tries") == (
        "task # failed in src/meta_harness/edge/slow.py:57 after # tries"
    )
    _slow(conn)
    tracker = Tracker()
    _file(tracker, Emitted(), Model(), signature="sig-slow")
    [(_, body, _)] = tracker.created
    assert "Reads of /v1/overview ran over # # since the last warning, the slowest took #" in body


def test_a_problem_its_check_finds_no_fault_in_files_nothing_and_its_card_says_why(conn) -> None:
    _seed(conn)
    tracker, events, model = Tracker(), Emitted(), Model(verdict=rules.NOT_A_BUG)

    assert _due(tracker, events, model) == []

    assert tracker.created == [] and [kind for kind, _ in events.emitted] == [assess.CHECKED]
    shown = store.one(conn, "sig-loud", NOW)
    assert shown["state"] == rules.SUGGESTED and not shown["filing_error"] and not shown["filing_waits"]
    assert shown["check"]["verdict"] == rules.NOT_A_BUG and shown["check"]["reason"] == REASON
    assert shown["check"]["cites"] == [f"{UPDATES}:42"] and shown["summary"] == REPORTS
    store.final(shown, filing.AUTOMATIC)
    assert "file_issue" in shown["buttons"] and not shown["attention"]
    assert shown["next_step"].startswith("Muxxy checked its code and found no fault, so it filed no issue.")
    # Its card recommends letting it go, and says why, though File issue stays one press away.
    moves.rank(shown, moves.Record())
    assert (shown["recommended"], shown["standing"]) == ("dismiss", "Watching")
    assert shown["why_first"].endswith("Muxxy checked its code and found no fault.")
    # It asks nothing of the sysadmin, and later passes claim nothing and pay for nothing.
    assert actions.for_health([shown], filing.AUTOMATIC) == []
    assert _due(tracker, events, model, hours=2) == [] and _due(tracker, events, model, hours=4) == []
    assert len(model.asked) == 1 and len(events.emitted) == 1 and _row(conn)["filing_tried_at"] == NOW


def test_with_no_model_for_the_check_nothing_is_filed_asked_for_or_counted_as_failed(conn, monkeypatch) -> None:
    _seed(conn)
    monkeypatch.setattr(
        assess, "settings", lambda: {"engine": "none", "max_response_tokens": 4000, "evidence_chars": 9}
    )
    tracker, events, model = Tracker(), Emitted(), Model()

    assert filing.mode(AUTOMATIC) == filing.OFF and filing.refusal(HEALTH) == filing.CHECKS_OFF
    assert _due(tracker, events, model) == [], "automatic filing stops"
    with pytest.raises(store.Refused, match="Check a System health problem has no model"):
        _file(tracker, events, model)
    shown = store.one(conn, "sig-loud", NOW)
    with pytest.raises(filing.FilingError) as raised:
        asyncio.run(assess.checked(shown, {}, events, model.transport(), NOW))

    assert not raised.value.sent and model.asked == [] and tracker.created == []
    assert _row(conn)["check_failed_at"] is None, "a check nobody asked for is no failure"


NO_VERDICT = "Its verdict is 'maybe', which is not one of bug, not_a_bug, unsure."


@pytest.mark.parametrize(
    ("said", "wrong"),
    [
        ({"verdict": "maybe"}, NO_VERDICT),
        ({"verdict": rules.UNSURE, "reason": " "}, "It left these parts empty: reason."),
        ({"problem": "", "tests": "\n"}, "It left these parts empty: problem, tests."),
    ],
)
def test_an_answer_the_check_cannot_use_is_asked_for_again_with_what_was_wrong(conn, said: dict, wrong: str) -> None:
    _seed(conn)
    tracker, events, model = Tracker(), Emitted(), Model(first=(said,))

    assert _due(tracker, events, model) == ["jira:VL-100"]

    first, second = model.asked
    assert second["prompt"].startswith(first["prompt"]) and f"- {wrong}" in second["prompt"]
    assert wrong not in first["prompt"] and second["cache"] == "bypass"
    row = _row(conn)
    assert row["assessment"]["verdict"] == rules.BUG and row["check_failed_at"] is None
    assert row["assessment"]["usd_cost"] == "0.0080", "what both asks cost"


def test_a_check_whose_every_answer_is_no_use_fails_once_and_waits_a_day(conn, caplog) -> None:
    _seed(conn)
    tracker, events, model = Tracker(), Emitted(), Model(verdict="maybe")

    assert _due(tracker, events, model) == []

    assert len(model.asked) == ai.ASKS and tracker.created == []
    row = _row(conn)
    assert row["assessment"] is None and row["check_failed_at"] == NOW
    assert row["filing_error"] == (
        f"Muxxy could not use the model's answer after 3 tries. {NO_VERDICT} Muxxy checks it again in a day"
    )
    [failed] = [r for r in caplog.records if "could not file problem" in r.getMessage()]
    assert problems.mark(failed) == "defect", "no other system failed"
    assert _due(tracker, events, model, hours=2) == [] and len(model.asked) == ai.ASKS


def test_an_inconclusive_automatic_check_leaves_filing_optional_but_approval_mode_still_asks(conn) -> None:
    _seed(conn)
    tracker, model = Tracker(), Model(verdict=rules.UNSURE)

    assert _due(tracker, Emitted(), model) == []

    assert tracker.created == []
    shown = store.one(conn, "sig-loud", NOW)
    store.final(shown, filing.AUTOMATIC)
    assert shown["check"]["verdict"] == rules.UNSURE and not shown["attention"]
    assert actions.for_health([shown], filing.AUTOMATIC) == []
    moves.rank(shown, moves.Record())
    assert (shown["standing"], shown["recommended"]) == ("Watching", "")
    assert "checks again" in shown["next_step"] and "After a deploy" in shown["next_step"]
    assert "file_issue" in shown["buttons"]
    store.final(shown, filing.ASK)
    assert shown["attention"]
    [need] = actions.for_health([shown], filing.ASK)
    assert need["action"] == "file_health_issue" and need["signature"] == "sig-loud"
    assert f"could not tell whether it is a fault: {REASON.rstrip('.')}." in need["what"]
    # Its button files it, with what the check found and no second check.
    filed = _file(tracker, Emitted(), model)
    [(title, body, _)] = tracker.created
    assert filed["ref"] == "jira:VL-100" and len(model.asked) == 1 and title == REPORTS
    assert "could not tell whether this is a fault in Muxxy: " + REASON in body and filing.FIND_FIRST in body


def test_an_inconclusive_check_can_lead_to_one_automatic_filing_without_a_person(conn) -> None:
    _seed(conn)
    tracker, events, model = Tracker(), Emitted(), Model(verdict=rules.UNSURE)
    assert _due(tracker, events, model) == []
    model.verdict = rules.BUG
    assert _due(tracker, events, model, hours=2) == []
    assert len(model.asked) == 1

    _seen(conn, 20, 3, 15)  # The week's count rose from 30 to 45.
    assert _due(tracker, events, model, hours=4) == ["jira:VL-100"]
    assert _due(tracker, events, model, hours=6) == []
    assert len(model.asked) == 2 and len(tracker.created) == 1
    assert _row(conn)["filed_by"] == filing.AUTOMATIC


@pytest.mark.parametrize("missing", [True, False])
def test_undoing_a_dismissal_keeps_the_decision_about_a_previous_issue(conn, missing: bool) -> None:
    _seed(conn)
    _file(Tracker(), Emitted(), Model(verdict=rules.UNSURE))
    conn.execute(
        "UPDATE planner.health_problem SET issue_missing_at = %s, issue_closed_at = %s, issue_closed_as = %s "
        "WHERE signature = 'sig-loud'",
        (NOW if missing else None, None if missing else NOW, None if missing else CLOSED_DONE),
    )
    store.dismiss(conn, "sig-loud", "day", "Wait for the next report", "admin", NOW)
    store.undismiss(conn, "sig-loud", now=NOW)
    shown = store.one(conn, "sig-loud", NOW)
    store.final(shown, filing.AUTOMATIC)
    assert shown["state"] == rules.SUGGESTED and shown["attention"]
    [need] = actions.for_health([shown], filing.AUTOMATIC)
    assert need["action"] == "file_health_issue"


def test_a_sysadmins_file_issue_files_what_the_check_found_no_fault_in_and_says_so(conn) -> None:
    _seed(conn)
    tracker, model = Tracker(), Model(verdict=rules.NOT_A_BUG)

    filed = _file(tracker, Emitted(), model)

    [(title, body, labels)] = tracker.created
    assert filed["ref"] == "jira:VL-100" and title == REPORTS and labels
    found = body.split("## What Muxxy's check found")[1].split("## Fix")[0]
    assert f"found no fault in Muxxy: {REASON}" in found and f"- `{UPDATES}:42`" in found
    assert filing.FIND_FIRST in body and filing.TEST_ONCE_KNOWN in body
    assert store.one(conn, "sig-loud", NOW)["state"] == rules.FILED


def test_a_problem_found_no_fault_in_is_checked_again_only_when_a_file_it_read_changed_or_it_grew_by_half(
    conn, monkeypatch
) -> None:
    files = {UPDATES: "def cap():\n    pass\n"}
    monkeypatch.setattr(assess, "source", lambda path: files.get(path))
    _seed(conn)
    tracker, model = Tracker(), Model(verdict=rules.NOT_A_BUG)
    _due(tracker, Emitted(), model)
    _due(tracker, Emitted(), model, hours=2)
    assert len(model.asked) == 1, "nothing changed"
    files[UPDATES] = "def cap():\n    return\n"
    _due(tracker, Emitted(), model, hours=4)
    assert len(model.asked) == 2, "a file it read changed"
    # Its week held 30 when it was checked: 44 is not half as many again, 45 is.
    _seen(conn, 20, 5, 14)
    _due(tracker, Emitted(), model, hours=6)
    assert len(model.asked) == 2
    _seen(conn, 21, 7, 1)
    _due(tracker, Emitted(), model, hours=8)
    assert len(model.asked) == 3 and tracker.created == []


def test_a_filed_or_fixing_problems_new_sightings_start_no_check(conn) -> None:
    _seed(conn)
    tracker, model = Tracker(), Model()
    _file(tracker, Emitted(), model)
    for hours, state in ((2, rules.FILED), (30, rules.FIXING)):
        conn.execute("UPDATE planner.health_problem SET state = %s WHERE signature = 'sig-loud'", (state,))
        _seen(conn, 30 + hours, hours, 60)
        asyncio.run(filing.follow(tracker, NOW + timedelta(hours=hours + 1), transport=model.transport()))
        _due(tracker, Emitted(), model, hours=hours + 1)
    assert len(model.asked) == 1


def test_a_closed_issue_its_check_finds_no_fault_in_stays_closed_once_per_close_until_a_sysadmin_opens_it(conn):
    _seed(conn)
    tracker, model = Tracker(), Model()
    _file(tracker, Emitted(), model)
    tracker.close("jira:VL-100", CLOSED_DONE)
    asyncio.run(filing.follow(tracker, NOW + timedelta(hours=2)))
    _seen(conn, 3, 3, 2)
    model.verdict = rules.NOT_A_BUG
    events = Emitted()
    follow = lambda hours: asyncio.run(  # noqa: E731
        filing.follow(tracker, NOW + timedelta(hours=hours), events, model.transport())
    )

    assert follow(4) == 0 and follow(6) == 0

    assert tracker.reopened == [] and len(model.asked) == 2, "one check for the comeback, not one per pass"
    assert events.moves() == [
        (
            "sig-loud",
            rules.FILED,
            rules.FILED,
            "it came back after its issue closed, and its check left the issue closed",
        )
    ]
    shown = store.one(conn, "sig-loud", NOW)
    store.final(shown, filing.AUTOMATIC)
    assert shown["buttons"][0] == "file_issue" and shown["issue"]["closed_as"] == CLOSED_DONE
    assert "so it left its issue closed" in shown["next_step"]
    # A sysadmin's File issue opens it again, saying what the check found, and pays for no check.
    filed = _file(tracker, Emitted(), model)
    assert (filed["ref"], filed["linked"]) == ("jira:VL-100", True) and tracker.reopened == ["jira:VL-100"]
    said = tracker.comments[-1][1]
    assert "a sysadmin opened it again" in said and f"found no fault in Muxxy: {REASON}" in said
    assert len(model.asked) == 2 and store.one(conn, "sig-loud", NOW)["issue"]["closed_as"] == ""


@pytest.mark.parametrize("priority", [rules.HIGH, rules.NORMAL])
@pytest.mark.parametrize(("verdict", "ask"), [(rules.NOT_A_BUG, False), (rules.UNSURE, True)])
def test_a_verified_fix_whose_problem_came_back_waits_for_a_person_only_when_the_check_is_unsure(
    conn, monkeypatch, priority: str, verdict: str, ask: bool
) -> None:
    asked: list[Any] = []

    async def answered(system, shown, schema, transport, again, job=filing.JOB, config=None, check=None):
        asked.append(shown)
        data = {"verdict": verdict, "reports": REPORTS, "reason": REASON, "cites": [], "title": "",
                "problem": "", "fix": "", "tests": ""}  # fmt: skip
        return data, "claude:claude-opus-5-5", "0.01"

    monkeypatch.setattr(filing, "structured", answered)
    deployed, verified = NOW - timedelta(hours=40), NOW - timedelta(hours=10)
    fixes._merged(
        conn, state=rules.VERIFIED, priority=priority, deployed_at=deployed, deploy_check="Deploy", verified_at=verified
    )
    fixes._sighting(conn, NOW - timedelta(hours=2), count=3)
    tracker, events = fixes.Tracker(), fixes.Events()

    fixes._advance(tracker, events, fixes.Host())
    fixes._advance(tracker, events, fixes.Host(), NOW + timedelta(hours=1))

    row = fixes._row(conn)
    assert (row["state"], row["issue_closed_at"], row["regressed_count"]) == (rules.FILED, verified, 1)
    assert tracker.moves == [] and tracker.comments == [] and len(asked) == 1
    assert [(p["from"], p["state"]) for kind, p in events.emitted if kind == verifying.CHANGED][-1] == (
        rules.REGRESSED,
        rules.FILED,
    )
    assert store.reopens(row)
    shown = store.one(conn, "sig-a", NOW)
    store.final(shown, filing.AUTOMATIC)
    assert shown["priority"] == priority and shown["attention"] is ask
    assert "file_issue" in shown["buttons"]
    assert bool(actions.for_health([shown], filing.AUTOMATIC)) is ask


def test_a_plan_that_leaves_a_problems_issue_out_is_kept_shown_and_read_by_its_next_check(conn) -> None:
    _seed(conn)
    tracker, model = Tracker(), Model(verdict=rules.NOT_A_BUG)
    _due(tracker, Emitted(), model)
    kept = assess.Check.of(_row(conn)["assessment"])
    conn.execute("UPDATE planner.health_problem SET issue_ref = 'jira:VL-7' WHERE signature = 'sig-loud'")
    assert not assess.due_again(kept, _row(conn), 30)

    later = NOW + timedelta(hours=2)
    assert store.plan_left_out(conn, "jira:VL-7", "g-000000000001", "The fallback works as meant.", later)

    assert store.one(conn, "sig-loud", NOW)["left_out"] == {
        "reason": "The fallback works as meant.",
        "goal_id": "g-000000000001",
        "at": later.isoformat(),
    }
    assert assess.due_again(kept, _row(conn), 30), "nothing silences it: it is due for a check"
    conn.execute("UPDATE planner.health_problem SET issue_ref = NULL WHERE signature = 'sig-loud'")
    _due(tracker, Emitted(), model, hours=3)
    assert len(model.asked) == 2
    left = model.asked[1]["prompt"].split("left this problem's issue out:")[1].split("The newest messages")[0]
    assert "The fallback works as meant." in left
