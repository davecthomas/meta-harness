# ruff: noqa: F811 - the conn fixture is imported from test_store
"""The Health page's rows, and what a sysadmin decides on one, kept through every sweep (VL-15202)."""

import threading
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from meta_harness import db
from meta_harness.health import rules, store

from .test_store import NOW, Events, conn, migrated, problem  # noqa: F401


def _state(was: str, of_kind: str = rules.DEFECT, **given: Any) -> str:
    args = {"suggestions": True, "rose": False, "current": True, "now": NOW, "dismissal": None, **given}
    return rules.state(was, of_kind, **args)


def test_a_defect_moves_to_suggested_only_while_suggestions_are_on_and_another_kind_stays_seen() -> None:
    assert _state(rules.SEEN) == rules.SUGGESTED
    assert _state(rules.SEEN, suggestions=False) == rules.SEEN
    assert _state(rules.SEEN, rules.WORK) == rules.SEEN
    # A problem no longer a defect goes back to seen; one filed or fixing is moved on by what files and fixes.
    assert _state(rules.SUGGESTED, rules.SETUP) == rules.SEEN
    assert _state(rules.FILED, rules.SETUP) == rules.FILED
    # A defect not seen this week is kept only for a sysadmin's choice, and is suggested to nobody.
    assert _state(rules.SEEN, current=False) == rules.SEEN
    # A suggested one goes back to seen once suggestions are off, or once it is kept past its week.
    assert _state(rules.SUGGESTED, suggestions=False) == rules.SEEN
    assert _state(rules.SUGGESTED, current=False) == rules.SEEN


def test_a_dismissal_holds_until_its_time_ends_or_the_problem_rises_unless_it_is_for_good() -> None:
    later = rules.Dismissal(NOW + timedelta(hours=1))
    assert _state(rules.DISMISSED, dismissal=later) == rules.DISMISSED
    assert _state(rules.DISMISSED, dismissal=later, now=NOW + timedelta(hours=2)) == rules.SUGGESTED
    assert _state(rules.DISMISSED, dismissal=later, rose=True) == rules.SUGGESTED
    good = rules.Dismissal(None)
    assert _state(rules.DISMISSED, dismissal=good, rose=True, now=NOW + timedelta(days=400)) == rules.DISMISSED


def _seed(conn: psycopg.Connection, *events: dict) -> list[dict]:
    store.ingest(conn, Events(list(events)), now=NOW)
    return store.refresh(conn, now=NOW)


def test_the_page_lists_defects_first_high_before_normal_and_work_under_the_task_it_names(
    conn: psycopg.Connection,
) -> None:
    _seed(
        conn,
        problem(1, 1, "sig-work", named=["t-61885281a206"], logger="l", path="p", line=1),
        problem(2, 0.5, "sig-normal", level="ERROR", named=[], logger="l", path="src/a.py", line=2, mark="defect"),
        problem(
            3,
            2,
            "sig-loud",
            level="ERROR",
            count=30,
            named=["g-073fb2a27c1c"],
            logger="l",
            path="p",
            line=3,
            mark="defect",
        ),
        problem(4, 1, "sig-setup", mark="setup", named=[], logger="l", path="p", line=4),
    )
    rows = store.listed(conn, now=NOW)
    assert [r["signature"] for r in rows] == ["sig-loud", "sig-normal", "sig-setup", "sig-work"]
    loud = rows[0]
    assert (loud["kind"], loud["priority"], loud["state"]) == (rules.DEFECT, rules.HIGH, rules.SUGGESTED)
    assert loud["counts"] == {"hour": 0, "day": 30, "week": 30}
    assert loud["goals"] == ["g-073fb2a27c1c"] and loud["tasks"] == []
    assert loud["buttons"] == ["file_issue", "dismiss", "open_logs"]
    work = rows[-1]
    assert work["under"] == "t-61885281a206" and work["tasks"] == ["t-61885281a206"]
    # A problem that is no defect is seen, and offers only its logs.
    assert work["state"] == rules.SEEN and work["buttons"] == ["open_logs"]
    assert rows[1]["path"] == "src/a.py" and rows[1]["line"] == 2 and rows[1]["counts"]["hour"] == 1


def test_only_a_dismissed_problem_carries_a_dismissal_and_it_is_listed_after_the_rest(
    conn: psycopg.Connection,
) -> None:
    _seed(
        conn,
        problem(1, 0.5, "sig-normal", level="ERROR", named=[], logger="l", path="p", line=1, mark="defect"),
        problem(2, 2, "sig-loud", level="ERROR", count=30, named=[], logger="l", path="p", line=2, mark="defect"),
    )
    assert [r["signature"] for r in store.listed(conn, now=NOW)] == ["sig-loud", "sig-normal"]
    store.dismiss(conn, "sig-loud", "day", "waits on another team", "root@example.com", now=NOW)
    rows = store.listed(conn, now=NOW)
    assert [r["signature"] for r in rows] == ["sig-normal", "sig-loud"]
    # The page draws a dismissal from this field alone, so only a dismissed problem carries one.
    assert rows[0]["dismissed"] is None and rows[1]["dismissed"]["reason"] == "waits on another team"


def test_a_dismissal_is_kept_through_sweeps_and_ends_when_its_time_does(conn: psycopg.Connection) -> None:
    _seed(conn, problem(1, 1, "sig-a", level="ERROR", named=[], logger="l", path="p", line=1, mark="defect"))
    store.dismiss(conn, "sig-a", "day", "the billing export waits on another team", "root@example.com", now=NOW)
    assert store.refresh(conn, now=NOW + timedelta(hours=1))[0]["state"] == rules.DISMISSED
    row = store.listed(conn, now=NOW + timedelta(hours=1))[0]
    assert row["dismissed"]["reason"] == "the billing export waits on another team"
    assert row["dismissed"]["for"] == "day" and row["buttons"] == ["undismiss", "open_logs"]
    back = store.refresh(conn, now=NOW + timedelta(days=1, hours=1))[0]
    assert back["state"] == rules.SUGGESTED and back["dismissed_reason"] is None


def test_a_dismissal_for_good_outlives_the_week(conn: psycopg.Connection) -> None:
    _seed(conn, problem(1, 1, "sig-a", level="ERROR", named=[], logger="l", path="p", line=1, mark="defect"))
    store.dismiss(conn, "sig-a", "good", "not ours to fix", "root@example.com", now=NOW)
    assert store.refresh(conn, now=NOW + timedelta(days=9)) == []
    kept = conn.execute("SELECT state FROM planner.health_problem WHERE signature = 'sig-a'").fetchone()
    assert kept == (rules.DISMISSED,)
    # It happens again: still dismissed, for good.
    store.ingest(
        conn,
        Events([problem(2, -24 * 9 + 1, "sig-a", level="ERROR", named=[], mark="defect")]),
        now=NOW + timedelta(days=9),
    )
    assert store.refresh(conn, now=NOW + timedelta(days=9))[0]["state"] == rules.DISMISSED


def test_only_a_suggested_filed_or_fixing_problem_is_dismissed_with_a_reason(conn: psycopg.Connection) -> None:
    _seed(conn, problem(1, 1, "sig-w", named=["t-61885281a206"], logger="l", path="p", line=1))
    # A task's own problem that is only seen has nothing to dismiss.
    with pytest.raises(store.Refused, match="a problem in that state is not dismissed"):
        store.dismiss(conn, "sig-w", "day", "why", "root@example.com", now=NOW)
    with pytest.raises(store.Refused, match="needs a reason"):
        store.dismiss(conn, "sig-w", "day", " ", "root@example.com", now=NOW)
    with pytest.raises(store.Refused, match="Pick one of those"):
        store.dismiss(conn, "sig-w", "month", "why", "root@example.com", now=NOW)
    with pytest.raises(store.NotFound):
        store.dismiss(conn, "sig-none", "day", "why", "root@example.com", now=NOW)


def test_a_chosen_kind_wins_over_the_rules_at_every_sweep_and_outlives_the_week(conn: psycopg.Connection) -> None:
    _seed(conn, problem(1, 1, "sig-s", mark="setup", named=[], logger="l", path="p", line=1))
    store.choose_kind(conn, "sig-s", rules.DEFECT, "root@example.com", now=NOW)
    # The choice shows at once, with the state it brings.
    assert (store.listed(conn, now=NOW)[0]["kind"], store.listed(conn, now=NOW)[0]["state"]) == (
        rules.DEFECT,
        rules.SUGGESTED,
    )
    assert store.listed(conn, now=NOW)[0]["kind_chosen"] is True
    # An outage behind it does not change what the sysadmin chose.
    found = store.refresh(conn, outage=lambda p: True, now=NOW + timedelta(hours=1))
    assert found[0]["kind"] == rules.DEFECT
    assert store.refresh(conn, now=NOW + timedelta(days=9)) == []
    store.ingest(conn, Events([problem(2, -24 * 9 + 1, "sig-s", mark="setup")]), now=NOW + timedelta(days=9))
    assert store.refresh(conn, now=NOW + timedelta(days=9))[0]["kind"] == rules.DEFECT
    with pytest.raises(store.Refused):
        store.choose_kind(conn, "sig-s", "bug", "root@example.com", now=NOW)


def test_a_dismissal_committed_while_a_sweep_works_is_never_written_over(conn: psycopg.Connection) -> None:
    _seed(conn, problem(1, 1, "sig-a", level="ERROR", named=[], logger="l", path="p", line=1, mark="defect"))
    done: list[str] = []

    def dismiss() -> None:
        with db.connect(autocommit=True) as other:
            store.dismiss(other, "sig-a", "week", "waits on another team", "root@example.com", now=NOW)
        done.append("dismissed")

    started: list[threading.Thread] = []

    def outage(found: dict) -> bool:
        # The page's dismissal arrives after the sweep read the row: it waits for the sweep's lock.
        if not started:
            started.append(threading.Thread(target=dismiss))
            started[0].start()
            started[0].join(timeout=0.5)
            assert not done, "the dismissal went in while the sweep held the row"
        return False

    store.refresh(conn, outage=outage, now=NOW + timedelta(minutes=5))
    started[0].join(timeout=10)
    assert done == ["dismissed"]
    store.refresh(conn, now=NOW + timedelta(minutes=10))
    assert conn.execute("SELECT state FROM planner.health_problem").fetchone() == (rules.DISMISSED,)


def test_a_sighting_that_names_three_ids_counts_once(conn: psycopg.Connection) -> None:
    named = ["t-111111111111", "t-222222222222", "g-333333333333"]
    _seed(conn, problem(1, 1, "sig-a", count=5, named=named, logger="l", path="p", line=1))
    row = store.listed(conn, now=NOW)[0]
    assert row["counts"] == {"hour": 5, "day": 5, "week": 5}
    assert row["tasks"] == ["t-111111111111", "t-222222222222"] and row["goals"] == ["g-333333333333"]


def test_a_work_problem_is_listed_under_the_task_its_newest_sighting_named(conn: psycopg.Connection) -> None:
    _seed(
        conn,
        problem(1, 3, "sig-w", named=["g-333333333333", "t-222222222222"], logger="l", path="p", line=1, mark="work"),
        problem(2, 2, "sig-w", named=["t-111111111111"], logger="l", path="p", line=1, mark="work"),
        problem(3, 1, "sig-g", named=["g-444444444444"], logger="l", path="p", line=2, mark="work"),
    )
    rows = {r["signature"]: r for r in store.listed(conn, now=NOW)}
    assert rows["sig-w"]["under"] == "t-111111111111"
    # One that names no task is listed under its goal.
    assert rows["sig-g"]["under"] == "g-444444444444"


def test_a_kind_change_never_lifts_a_timed_dismissal(conn: psycopg.Connection) -> None:
    _seed(conn, problem(1, 1, "sig-a", level="ERROR", count=30, named=[], logger="l", path="p", line=1, mark="defect"))
    store.dismiss(conn, "sig-a", "week", "known", "root@example.com", now=NOW)
    store.choose_kind(conn, "sig-a", rules.WORK, "root@example.com", now=NOW)
    store.choose_kind(conn, "sig-a", rules.DEFECT, "root@example.com", now=NOW)
    row = store.listed(conn, now=NOW)[0]
    assert (row["state"], row["priority"]) == (rules.DISMISSED, rules.HIGH)
    assert store.refresh(conn, now=NOW + timedelta(minutes=5))[0]["state"] == rules.DISMISSED


def test_a_dismissal_and_a_chosen_kind_are_undone(conn: psycopg.Connection) -> None:
    _seed(conn, problem(1, 1, "sig-a", level="ERROR", named=[], logger="l", path="p", line=1, mark="defect"))
    store.dismiss(conn, "sig-a", "good", "known", "root@example.com", now=NOW)
    store.undismiss(conn, "sig-a", now=NOW)
    row = store.listed(conn, now=NOW)[0]
    assert (row["state"], row["dismissed"], row["buttons"]) == (
        rules.SUGGESTED,
        None,
        ["file_issue", "dismiss", "open_logs"],
    )
    with pytest.raises(store.Refused, match="no dismissal to undo"):
        store.undismiss(conn, "sig-a", now=NOW)
    store.choose_kind(conn, "sig-a", rules.SETUP, "root@example.com", now=NOW)
    assert store.listed(conn, now=NOW)[0]["state"] == rules.SEEN
    store.choose_kind(conn, "sig-a", None, "root@example.com", now=NOW)
    row = store.listed(conn, now=NOW)[0]
    assert (row["kind"], row["kind_chosen"], row["state"]) == (rules.DEFECT, False, rules.SUGGESTED)


def test_a_kept_problem_that_comes_back_starts_its_first_seen_again(conn: psycopg.Connection) -> None:
    _seed(conn, problem(1, 1, "sig-a", level="ERROR", named=[], logger="l", path="p", line=1, mark="defect"))
    store.choose_kind(conn, "sig-a", rules.DEFECT, "root@example.com", now=NOW)
    later = NOW + timedelta(days=20)
    assert store.listed(conn, now=later) == [] and len(store.listed(conn, now=later, quiet=True)) == 1
    store.ingest(conn, Events([problem(2, -24 * 20 + 1, "sig-a", level="ERROR", mark="defect")]), now=later)
    store.refresh(conn, now=later)
    row = store.listed(conn, now=later)[0]
    assert row["first_seen"] == row["last_seen"] == (later - timedelta(hours=1)).isoformat()


def test_a_dismissed_problem_is_listed_after_the_rest_of_its_kind_whatever_its_priority(
    conn: psycopg.Connection,
) -> None:
    _seed(
        conn,
        problem(1, 1, "sig-high", level="ERROR", count=30, named=[], logger="l", path="p", line=1, mark="defect"),
        problem(2, 1, "sig-normal", level="ERROR", named=[], logger="l", path="p", line=2, mark="defect"),
    )
    store.dismiss(conn, "sig-high", "week", "known", "root@example.com", now=NOW)
    assert [r["signature"] for r in store.listed(conn, now=NOW)] == ["sig-normal", "sig-high"]


def test_the_logs_are_searched_by_what_every_time_the_line_was_logged_has_in_common() -> None:
    assert store.search("goal g-073fb2a27c1c reached its cap of 60 updates") == "reached its cap of"
    assert store.search("could not write the update") == "could not write the update"


def _row(**given: Any) -> dict:
    return {
        "state": rules.SEEN, "priority": rules.NORMAL, "kind": rules.WORK, "buttons": ["open_logs"], "message": "",
        "filing_error": "", "fix_error": "", "auto_start": {"state": "none", "why": ""}, "goal_id": "", "refiled": "",
        **given,
    }  # fmt: skip


@pytest.mark.parametrize(
    "given",
    [
        # Only a sysadmin can fix a setup problem, whatever its priority.
        {"kind": rules.SETUP},
        # A problem with Muxxy's own systems, whatever its kind or priority.
        {"kind": rules.DEFECT, "message": "the planner lost its connection: the database is not reachable"},
        # A high defect someone must act on.
        {"kind": rules.DEFECT, "priority": rules.HIGH, "state": rules.SUGGESTED},
        {"kind": rules.DEFECT, "priority": rules.HIGH, "state": rules.FILED},
        {"kind": rules.DEFECT, "priority": rules.HIGH, "state": rules.REGRESSED},
        {"kind": rules.DEFECT, "priority": rules.HIGH, "state": rules.FILED, "goal_id": "g-1", "refiled": "regressed"},
        # Something failed or was held.
        {"filing_error": "the tracker refused it"},
        {"kind": rules.DEFECT, "state": rules.FIXING, "fix_error": "the code host refused the branch"},
        {"kind": rules.DEFECT, "state": rules.FILED, "auto_start": {"state": "held", "why": "a limit"}},
        # An action is offered.
        {"kind": rules.DEFECT, "state": rules.SUGGESTED, "buttons": ["file_issue", "dismiss"]},
        {"kind": rules.DEFECT, "state": rules.FILED, "buttons": ["fix_it", "dismiss"]},
    ],
)
def test_a_problem_that_needs_a_sysadmin_is_marked_for_attention(given: dict) -> None:
    assert store.attention(_row(**given))


@pytest.mark.parametrize(
    "given",
    [
        # A work problem, or a normal defect with nothing offered, is read, not acted on.
        {},
        {"kind": rules.DEFECT, "state": rules.SUGGESTED},
        # A high defect whose goal is at work on it waits for no one.
        {"kind": rules.DEFECT, "priority": rules.HIGH, "state": rules.FILED, "goal_id": "g-1"},
        {"kind": rules.DEFECT, "priority": rules.HIGH, "state": rules.FIXING},
        {"kind": rules.DEFECT, "priority": rules.HIGH, "state": rules.FIX_MERGED},
        {"kind": rules.DEFECT, "priority": rules.HIGH, "state": rules.VERIFIED},
        {"kind": rules.SETUP, "state": rules.FIXING},
        # A high setup or outside outage is the outside system's; one dismissed waits until its dismissal ends.
        {"kind": rules.OUTAGE, "priority": rules.HIGH},
        {"kind": rules.SETUP, "state": rules.DISMISSED, "buttons": ["undismiss"], "filing_error": "x"},
    ],
)
def test_a_problem_that_waits_for_no_one_is_not_marked_for_attention(given: dict) -> None:
    assert not store.attention(_row(**given))


def test_a_listed_row_holds_what_attention_reads(conn: psycopg.Connection) -> None:
    _seed(
        conn,
        problem(1, 2, "sig-loud", level="ERROR", count=30, named=[], logger="l", path="p", line=1, mark="defect"),
        problem(2, 1, "sig-work", named=["t-61885281a206"], logger="l", path="p", line=2),
    )
    rows = {r["signature"]: r for r in store.listed(conn, now=NOW)}
    assert store.attention(rows["sig-loud"]) and not store.attention(rows["sig-work"])
