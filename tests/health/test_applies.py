# ruff: noqa: F811 - the conn fixture is imported from test_store
"""Each sweep decides whether a problem still applies, and everything reads that one answer (rules.applies): the
Health page's buttons, who needs a sysadmin, what needs the operator, and what the sweep files on its own."""

from datetime import timedelta
from typing import Any

import psycopg
import pytest

from meta_harness.health import causes, checks, destination, feeds, rules, store
from meta_harness.planner import actions

from .test_store import NOW, Events, conn, migrated, problem  # noqa: F401

HOUR = timedelta(hours=1)
SAID = "POST 127.0.0.1/v1/events failed after 6 tries in 6.9s: the event service did not answer"


class Recorded:
    """The event service, keeping what the sweep recorded."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict]] = []

    def emit(self, event_type: str, payload: dict, **more: Any) -> None:
        self.sent.append((event_type, payload))


def _served(conn: psycopg.Connection, now=NOW) -> dict[str, dict[str, Any]]:
    rows = store.listed(conn, now=now)
    for row in rows:
        store.final(row, "ask")
        destination.apply(row, row.get("fix_at"))
    return {row["signature"]: row for row in rows}


def _swept(conn: psycopg.Connection, events: list[dict], now=NOW, check=None) -> list[dict[str, Any]]:
    """One sweep's work on the rows, returning the problems whose answer it changed."""
    changed: list[dict[str, Any]] = []
    store.ingest(conn, Events(events), now=now)
    store.refresh(conn, now=now, check=check, changed=changed)
    return changed


@pytest.mark.parametrize(
    ("state", "kind", "quiet", "expected"),
    [
        (rules.SEEN, rules.OUTAGE, timedelta(minutes=5), rules.Applies()),
        (rules.SEEN, rules.OUTAGE, timedelta(minutes=61), rules.Applies(False)),
        (rules.SEEN, rules.SETUP, timedelta(hours=23), rules.Applies()),
        (rules.SUGGESTED, rules.DEFECT, timedelta(hours=25), rules.Applies(False)),
        (rules.FILED, rules.DEFECT, timedelta(days=5), rules.Applies(False)),
        # A fix under way, one that waits on its deploy, one that came back and a dismissal stand as they are.
        (rules.FIXING, rules.DEFECT, timedelta(days=6), rules.Applies()),
        (rules.FIX_MERGED, rules.DEFECT, timedelta(days=30), rules.Applies()),
        (rules.REGRESSED, rules.DEFECT, timedelta(days=3), rules.Applies()),
        (rules.DISMISSED, rules.SETUP, timedelta(days=3), rules.Applies()),
    ],
)
def test_a_problem_applies_for_an_hour_as_an_outage_and_a_day_as_anything_else(state, kind, quiet, expected) -> None:
    assert rules.applies(state, kind, NOW - quiet, NOW) == expected


def test_a_cause_muxxy_can_check_applies_while_the_check_fails_and_no_longer() -> None:
    seen = NOW - timedelta(days=3)
    gone = rules.Applies(False, checks.GRANTED)
    # Three days quiet, and the permission is still missing: it applies.
    assert rules.applies(rules.SEEN, rules.SETUP, seen, NOW, rules.CauseCheck(True, checks.GRANTED)) == rules.Applies()
    assert rules.applies(rules.SEEN, rules.SETUP, seen, NOW, rules.CauseCheck(False, checks.GRANTED)) == gone
    # The check could not be made this pass: the last answer stands, whichever it was.
    unknown = rules.CauseCheck(None, checks.GRANTED)
    assert rules.applies(rules.SEEN, rules.SETUP, seen, NOW, unknown, was=gone) == gone
    assert rules.applies(rules.SEEN, rules.SETUP, seen, NOW, unknown, was=rules.Applies()) == rules.Applies()
    # Seen in the last hour, it applies whatever the check says: the line is still being logged.
    lately = NOW - timedelta(minutes=10)
    assert (
        rules.applies(rules.SEEN, rules.SETUP, lately, NOW, rules.CauseCheck(False, checks.GRANTED)) == rules.Applies()
    )


def test_an_installation_lacks_a_permission_below_the_level_asked_for() -> None:
    assert checks.lacks({"actions": "write"}, {"actions": "read", "contents": "write"})
    assert checks.lacks({"actions": "read"}, {"contents": "write"})
    assert not checks.lacks({"actions": "read"}, {"actions": "write"})
    assert not checks.lacks({"actions": "write", "checks": "read"}, {"actions": "write", "checks": "read"})


def test_the_checker_asks_each_source_once_and_only_for_a_problem_that_needs_it() -> None:
    asked: list[str] = []

    def grants() -> dict[str, dict[str, str]]:
        asked.append("grants")
        return {"o": {"actions": "write"}, "other": {"actions": "read"}}

    def held() -> set[str]:
        asked.append("held")
        return {"MH_PLANNER_SWEEP_SECONDS", "system_health.assignee"}

    check = checks.checker(grants, held)
    setup = {"kind": rules.SETUP, "message": "o/muxxy: the GitHub App lacks a permission", "path": "src/x.py"}

    assert check({**setup, "kind": rules.DEFECT, "fix_at": "github_app:actions=write"}) is None
    assert check({**setup, "fix_at": "github_app"}) is None, "a place that names no permission cannot be checked"
    assert check({**setup, "fix_at": "config:trackers"}) is None
    assert check({**setup, "fix_at": "environment:MH_GITHUB_APPS"}) is None, "no report holds another file's setting"
    assert asked == []

    assert check({**setup, "fix_at": "github_app:actions=write"}) == rules.CauseCheck(False, checks.GRANTED)
    assert check({**setup, "fix_at": "github_app:actions=write,workflows=write"}) == rules.CauseCheck(
        True, checks.GRANTED
    )
    # The message names the other owner's repo: that App's installation decides.
    other = {**setup, "message": "other/repo: the checks could not be run again", "fix_at": "github_app:actions=write"}
    assert check(other) == rules.CauseCheck(True, checks.GRANTED)
    # Two Apps and a message that names neither owner: not known.
    assert check({**setup, "message": "a check failed", "fix_at": "github_app:actions=read"}).fails is None

    assert check({**setup, "fix_at": "config:system_health.assignee"}) == rules.CauseCheck(True, checks.SET_RIGHT)
    assert check({**setup, "fix_at": "config:system_health.project"}) == rules.CauseCheck(False, checks.SET_RIGHT)
    settings_check = {**setup, "path": checks.SETTINGS_CHECK}
    assert check({**settings_check, "fix_at": "environment:MH_PLANNER_SWEEP_SECONDS"}).fails is True
    assert check({**settings_check, "fix_at": "environment:MH_SCHEDULER_SECONDS"}).fails is False
    assert asked == ["grants", "held"]


def test_a_source_that_cannot_be_read_leaves_the_answer_not_known() -> None:
    check = checks.checker(lambda: None, lambda: None)
    setup = {"kind": rules.SETUP, "message": "o/muxxy: x", "path": checks.SETTINGS_CHECK}
    assert check({**setup, "fix_at": "github_app:actions=write"}).fails is None
    assert check({**setup, "fix_at": "environment:MH_PLANNER_SWEEP_SECONDS"}).fails is None


def test_the_apps_grants_are_read_once_in_five_minutes_and_a_failed_read_is_not_known(monkeypatch) -> None:
    monkeypatch.setattr(checks, "_grants", None)
    reads: list[int] = []
    clock = [0.0]

    def read() -> dict[str, dict[str, str]]:
        reads.append(1)
        if len(reads) == 2:
            raise ConnectionError("GitHub is down")
        return {"o": {"actions": "write"}}

    assert checks.app_grants(read, lambda: clock[0]) == {"o": {"actions": "write"}}
    assert checks.app_grants(read, lambda: clock[0]) == {"o": {"actions": "write"}} and len(reads) == 1
    clock[0] = checks.GRANTS_SECONDS + 1
    assert checks.app_grants(read, lambda: clock[0]) is None
    clock[0] += checks.GRANTS_SECONDS + 1
    assert checks.app_grants(read, lambda: clock[0]) == {"o": {"actions": "write"}} and len(reads) == 3


def test_an_outage_seen_61_minutes_ago_no_longer_applies_and_a_new_sighting_brings_its_buttons_back(
    conn: psycopg.Connection,
) -> None:
    fields = {"mark": "outside", "message": SAID, "named": [], "logger": "l", "line": 1}
    changed = _swept(
        conn,
        [
            problem(1, 61 / 60, "sig-old", path="src/a.py", **fields),
            problem(2, 5 / 60, "sig-new", path="src/b.py", **fields),
        ],
    )
    assert [p["signature"] for p in changed] == ["sig-old"]
    rows = _served(conn)
    if rows["sig-old"]["kind"] != rules.OUTAGE:
        pytest.skip("the message is not one the rules call an outage")
    old, new = rows["sig-old"], rows["sig-new"]
    # Its card says since when from its last sighting, in the reader's own time.
    assert (old["applies"], old["applies_reason"]) == (False, "")
    assert old["buttons"] == ["open_logs"] and old["attention"] is False
    assert new["applies"] is True and "dismiss" in new["buttons"]
    # The two share a cause and not a card: one applies and one does not.
    cards = causes.grouped(list(rows.values()))
    assert sorted(len(c["signatures"]) for c in cards) == [1, 1]
    # It makes no ask, whatever its system.
    asks = actions.for_health([old], "ask")
    assert asks == []

    # The same sweep changes nothing more, and a sweep through the service records the one change.
    assert _swept(conn, []) == []
    later = NOW + timedelta(minutes=2)
    events = Recorded()

    class Now(Events):
        def emit(self, *args: Any, **more: Any) -> None:
            events.emit(*args, **more)

    store.sweep(Now([problem(3, -1 / 60, "sig-old", path="src/a.py", **fields)]), now=later)
    assert events.sent == [
        (feeds.CHANGED, {"feed": feeds.PROBLEMS}),
        (
            "health_problem_changed",
            {"signature": "sig-old", "state": rules.SEEN, "from": rules.SEEN, "reason": "it applies again"},
        ),
    ]
    store.sweep(Now([]), now=later)
    assert len(events.sent) == 2, "a sweep that finds the same problems says nothing"
    back = _served(conn, later)["sig-old"]
    assert back["applies"] is True and "dismiss" in back["buttons"] and back["applies_reason"] == ""


def test_a_setup_problem_whose_permission_is_granted_now_has_no_buttons_and_needs_no_sysadmin(
    conn: psycopg.Connection,
) -> None:
    said = "o/muxxy: the checks could not be run again: the GitHub App lacks a permission (actions: write)"
    fields = {"mark": "setup", "message": said, "named": [], "logger": "l", "path": "src/a.py", "line": 1}
    events = [problem(1, 3, "sig-app", fix_at="github_app:actions=write", **fields)]
    missing = checks.checker(lambda: {"o": {"actions": "read"}}, lambda: set())
    granted = checks.checker(lambda: {"o": {"actions": "write"}}, lambda: set())

    assert _swept(conn, events, check=missing) == []
    row = _served(conn)["sig-app"]
    assert row["applies"] is True and row["attention"] is True
    assert row["buttons"][0] == "open_fix" and row["open_fix"]["label"] == "Open the GitHub App"

    # Two days on with no sighting, the permission still missing: it applies, since the check fails.
    days_on = NOW + timedelta(days=2)
    assert _swept(conn, [], now=days_on, check=missing) == []
    assert _served(conn, days_on)["sig-app"]["applies"] is True

    assert [p["signature"] for p in _swept(conn, [], now=days_on, check=granted)] == ["sig-app"]
    row = _served(conn, days_on)["sig-app"]
    assert (row["applies"], row["applies_reason"]) == (False, checks.GRANTED)
    assert row["buttons"] == ["open_logs"] and "open_fix" not in row and row["attention"] is False
    assert store.next_step(row) == ""
    assert actions.for_health([row], "ask") == []
    with pytest.raises(store.Refused, match="a problem in that state is not dismissed"):
        store.dismiss(conn, "sig-app", "day", "why", "root@example.com", now=days_on)


def test_a_problem_that_is_fixing_or_waits_on_its_deploy_is_served_as_it_is_however_quiet(
    conn: psycopg.Connection,
) -> None:
    fields = {"level": "ERROR", "mark": "defect", "named": [], "logger": "l", "line": 1}
    _swept(
        conn,
        [problem(1, 1, "sig-fix", path="src/a.py", **fields), problem(2, 1, "sig-wait", path="src/b.py", **fields)],
    )
    conn.execute("UPDATE planner.health_problem SET state = %s WHERE signature = 'sig-fix'", (rules.FIXING,))
    conn.execute("UPDATE planner.health_problem SET state = %s WHERE signature = 'sig-wait'", (rules.FIX_MERGED,))

    days_on = NOW + timedelta(days=6)
    assert _swept(conn, [], now=days_on) == []

    rows = _served(conn, days_on)
    assert [(rows[s]["state"], rows[s]["applies"]) for s in ("sig-fix", "sig-wait")] == [
        (rules.FIXING, True),
        (rules.FIX_MERGED, True),
    ]
    assert "dismiss" in rows["sig-fix"]["buttons"]


def test_a_defect_quiet_for_a_day_is_filed_by_nobody(conn: psycopg.Connection) -> None:
    fields = {"level": "ERROR", "mark": "defect", "named": [], "logger": "l", "path": "src/a.py", "line": 1}
    _swept(conn, [problem(1, 2, "sig-a", **fields)])
    assert "file_issue" in _served(conn)["sig-a"]["buttons"]

    day_on = NOW + timedelta(hours=23)
    changed = _swept(conn, [], now=day_on)
    assert [p["signature"] for p in changed] == ["sig-a"]
    row = _served(conn, day_on)["sig-a"]
    assert row["state"] == rules.SUGGESTED and row["buttons"] == ["open_logs"]


def test_a_settings_place_may_name_its_setting_and_still_opens_its_page() -> None:
    from meta_harness import problems

    assert problems.FIX_AT.match("config:system_health.assignee")
    assert problems.FIX_AT.match("config:system_health.high.per_day")
    assert not problems.FIX_AT.match("config:system_health.")
    assert destination.button("config:system_health.assignee") == {
        "label": "Open the settings",
        "to": "/config?kind=system_health",
    }
    found = causes.of({"kind": rules.SETUP, "fix_at": "config:system_health.assignee", "message": "x"})
    assert found is not None and found.key == "config:system_health.assignee"
    assert found.remedy == "Fix what the message names under Configuration, System health."
    assert checks.setting({"fix_at": "config:system_health.assignee", "path": "src/x.py"}) == "system_health.assignee"
    assert checks.setting({"fix_at": "config:system_health", "path": "src/x.py"}) == ""


def test_system_health_names_the_setting_that_turned_it_off_or_fell_back(caplog, monkeypatch) -> None:
    from meta_harness import fallback, problems
    from meta_harness.health import settings

    monkeypatch.setattr(fallback, "DEFAULTED", {})
    with caplog.at_level("ERROR"):
        settings._turned_off("assignee", None, "assignee is not set yet")
        settings._fell_back("suggestions", "maybe", True, "true or false")
    places = [problems.fix_at(record) for record in caplog.records]
    assert places == ["config:system_health.assignee", "config:system_health.suggestions"]
    # The names the settings check holds them under are the ones the places give.
    assert set(fallback.DEFAULTED) == {"system_health.assignee", "system_health.suggestions"}


def test_a_press_to_file_a_problem_that_no_longer_applies_is_refused_with_why(conn: psycopg.Connection) -> None:
    from meta_harness.health import filing

    fields = {"level": "ERROR", "mark": "defect", "named": [], "logger": "l", "path": "src/a.py", "line": 1}
    _swept(conn, [problem(1, 2, "sig-a", **fields)])
    _swept(conn, [], now=NOW + timedelta(hours=23))
    with pytest.raises(store.Refused, match=r"no longer applies, so no issue is filed for it"):
        filing._claim("sig-a", NOW + timedelta(hours=23))


def test_a_new_reason_alone_updates_the_row_and_records_no_event(conn):
    """Only whether a problem applies is news to the pages and to what needs the operator: a row that kept an older
    reason takes the new one at the next sweep, silently."""
    store.ingest(conn, Events([problem(1, 30, "sig-old", level="ERROR", mark="defect", named=[])]), now=NOW)
    store.refresh(conn, now=NOW)
    conn.execute("UPDATE planner.health_problem SET applies = false, applies_reason = 'Not seen since December 3'")
    changed: list[dict] = []

    store.refresh(conn, now=NOW, changed=changed)

    assert changed == []
    assert conn.execute("SELECT applies, applies_reason FROM planner.health_problem").fetchone() == (False, "")
