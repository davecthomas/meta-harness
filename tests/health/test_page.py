"""The Health page's rows, and what a sysadmin decides on one, kept through every sweep (VL-15202)."""

from datetime import timedelta

import pytest

from meta_harness.health import rules, store

from .test_store import NOW, Events, conn, migrated, problem  # noqa: F401


def _state(was: str, of_kind: str = rules.DEFECT, **given) -> str:
    args = {"suggestions": True, "rose": False, "current": True, "now": NOW, "dismissal": None, **given}
    return rules.state(was, of_kind, **args)


def test_a_defect_moves_to_suggested_only_while_suggestions_are_on_and_another_kind_stays_seen():
    assert _state(rules.SEEN) == rules.SUGGESTED
    assert _state(rules.SEEN, suggestions=False) == rules.SEEN
    assert _state(rules.SEEN, rules.WORK) == rules.SEEN
    # A problem no longer a defect goes back to seen; one filed or fixing is moved on by what files and fixes.
    assert _state(rules.SUGGESTED, rules.SETUP) == rules.SEEN
    assert _state(rules.FILED, rules.SETUP) == rules.FILED
    # A defect not seen this week is kept only for a sysadmin's choice, and is suggested to nobody.
    assert _state(rules.SEEN, current=False) == rules.SEEN


def test_a_dismissal_holds_until_its_time_ends_or_the_problem_rises_unless_it_is_for_good():
    later = rules.Dismissal(NOW + timedelta(hours=1))
    assert _state(rules.DISMISSED, dismissal=later) == rules.DISMISSED
    assert _state(rules.DISMISSED, dismissal=later, now=NOW + timedelta(hours=2)) == rules.SUGGESTED
    assert _state(rules.DISMISSED, dismissal=later, rose=True) == rules.SUGGESTED
    good = rules.Dismissal(None)
    assert _state(rules.DISMISSED, dismissal=good, rose=True, now=NOW + timedelta(days=400)) == rules.DISMISSED


def _seed(conn, *events: dict) -> list[dict]:  # noqa: F811
    store.ingest(conn, Events(list(events)), now=NOW)
    return store.refresh(conn, now=NOW)


def test_the_page_lists_defects_first_high_before_normal_and_work_under_the_task_it_names(conn):  # noqa: F811
    _seed(
        conn,
        problem(1, 1, "sig-work", named=["t-61885281a206"], logger="l", path="p", line=1),
        problem(2, 0.5, "sig-normal", level="ERROR", named=[], logger="l", path="src/a.py", line=2),
        problem(3, 2, "sig-loud", level="ERROR", count=30, named=["g-073fb2a27c1c"], logger="l", path="p", line=3),
        problem(4, 1, "sig-setup", mark="setup", named=[], logger="l", path="p", line=4),
    )
    rows = store.listed(conn, now=NOW)
    assert [r["signature"] for r in rows] == ["sig-loud", "sig-normal", "sig-setup", "sig-work"]
    loud = rows[0]
    assert (loud["kind"], loud["priority"], loud["state"]) == (rules.DEFECT, rules.HIGH, rules.SUGGESTED)
    assert loud["counts"] == {"hour": 0, "day": 30, "week": 30}
    assert loud["goals"] == ["g-073fb2a27c1c"] and loud["tasks"] == []
    assert loud["buttons"] == ["dismiss", "open_logs"]
    work = rows[-1]
    assert work["under"] == "t-61885281a206" and work["tasks"] == ["t-61885281a206"]
    # A problem that is no defect is seen, and offers only its logs.
    assert work["state"] == rules.SEEN and work["buttons"] == ["open_logs"]
    assert rows[1]["path"] == "src/a.py" and rows[1]["line"] == 2 and rows[1]["counts"]["hour"] == 1


def test_a_dismissal_is_kept_through_sweeps_and_ends_when_its_time_does(conn):  # noqa: F811
    _seed(conn, problem(1, 1, "sig-a", level="ERROR", named=[], logger="l", path="p", line=1))
    store.dismiss(conn, "sig-a", "day", "the billing export waits on another team", "root@example.com", now=NOW)
    assert store.refresh(conn, now=NOW + timedelta(hours=1))[0]["state"] == rules.DISMISSED
    row = store.listed(conn, now=NOW + timedelta(hours=1))[0]
    assert row["dismissed"]["reason"] == "the billing export waits on another team"
    assert row["dismissed"]["for"] == "day" and row["buttons"] == ["open_logs"]
    back = store.refresh(conn, now=NOW + timedelta(days=1, hours=1))[0]
    assert back["state"] == rules.SUGGESTED and back["dismissed_reason"] is None


def test_a_dismissal_for_good_outlives_the_week(conn):  # noqa: F811
    _seed(conn, problem(1, 1, "sig-a", level="ERROR", named=[], logger="l", path="p", line=1))
    store.dismiss(conn, "sig-a", "good", "not ours to fix", "root@example.com", now=NOW)
    assert store.refresh(conn, now=NOW + timedelta(days=9)) == []
    kept = conn.execute("SELECT state FROM planner.health_problem WHERE signature = 'sig-a'").fetchone()
    assert kept == (rules.DISMISSED,)
    # It happens again: still dismissed, for good.
    store.ingest(conn, Events([problem(2, -24 * 9 + 1, "sig-a", level="ERROR", named=[])]), now=NOW + timedelta(days=9))
    assert store.refresh(conn, now=NOW + timedelta(days=9))[0]["state"] == rules.DISMISSED


def test_only_a_suggested_filed_or_fixing_problem_is_dismissed_with_a_reason(conn):  # noqa: F811
    _seed(conn, problem(1, 1, "sig-w", named=["t-61885281a206"], logger="l", path="p", line=1))
    with pytest.raises(store.Refused, match="only a suggested, filed or fixing one"):
        store.dismiss(conn, "sig-w", "day", "why", "root@example.com", now=NOW)
    with pytest.raises(store.Refused, match="needs a reason"):
        store.dismiss(conn, "sig-w", "day", " ", "root@example.com", now=NOW)
    with pytest.raises(store.Refused, match="Pick one of those"):
        store.dismiss(conn, "sig-w", "month", "why", "root@example.com", now=NOW)
    with pytest.raises(store.NotFound):
        store.dismiss(conn, "sig-none", "day", "why", "root@example.com", now=NOW)


def test_a_chosen_kind_wins_over_the_rules_at_every_sweep_and_outlives_the_week(conn):  # noqa: F811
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
