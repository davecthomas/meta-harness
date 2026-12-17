# ruff: noqa: F811 - the conn fixture is imported from test_store
"""A filed issue says only what is known (health/filing.py): the draft names a cause only from where the exception
was raised, code writes the Fix section of a record that carried none, File issue and Send to the self-healing
goal are a defect's alone,
and an issue is told once when the sweep gives its problem another kind."""

import asyncio
from datetime import timedelta

import pytest

from meta_harness import prompts
from meta_harness.health import filing, rules, store

from .test_filing import HEALTH, Emitted, Model, Tracker, _file, _seed, named_work, offline  # noqa: F401
from .test_store import NOW, Events, conn, migrated, problem  # noqa: F401

pytestmark = pytest.mark.db

FRAMES = [
    "src/meta_harness/planner/sweep.py:40 in run",
    "src/meta_harness/health/rules.py:30 in kind",
    "psycopg/cursor.py:97 in execute",
]


def _seen_again(conn, hours_ago: float = 0.5, **payload) -> None:
    """One more report of the loud defect, as the filing tests seed it."""
    seeded = {"level": "ERROR", "logger": "meta_harness.planner", "path": "src/meta_harness/planner/updates.py"}
    store.ingest(conn, Events([problem(9, hours_ago, "sig-loud", **{**seeded, "line": 42, **payload})]), now=NOW)


def test_a_record_with_no_exception_gets_the_fix_section_code_wrote_and_the_model_names_no_cause(conn):
    _seed(conn)
    tracker, model = Tracker(), Model()

    _file(tracker, Emitted(), model)

    [asked] = model.asked
    # The model is shown nothing that says why, so it is asked for no fix and told to name no cause.
    assert asked["system_prompt"].startswith(prompts.render(filing.NO_EXCEPTION_SYSTEM).text)
    assert "name no cause and propose no fix" in asked["system_prompt"]
    assert sorted(asked["response_schema"]["properties"]) == ["problem", "tests", "title"]
    [(_, body, _)] = tracker.created
    fix = body.split("## Fix")[1].split("## Tests")[0]
    assert "only reports the failure, and its record carried no exception" in fix
    assert "starting from the code that calls `src/meta_harness/planner/updates.py:42`" in fix
    # What the fake model wrote as a fix is nowhere in the issue.
    assert "Stop writing updates" not in body and filing.RAISED_AT not in body


def test_a_record_with_an_exception_gives_the_model_its_frames_and_the_issue_says_where_it_was_raised(conn):
    _seed(conn)
    _seen_again(conn, mark="defect", named=["g-073fb2a27c1c"], frames=FRAMES)
    assert store.one(conn, "sig-loud", NOW)["row"]["frames"] == FRAMES
    tracker, model = Tracker(), Model()

    _file(tracker, Emitted(), model)

    [asked] = model.asked
    assert asked["system_prompt"].startswith(prompts.render(filing.SYSTEM).text)
    assert "Name a cause only when they show it" in asked["system_prompt"]
    assert "fix" in asked["response_schema"]["properties"]
    for frame in FRAMES:
        assert frame in asked["prompt"]
    # The code around the innermost frame in Muxxy's own code, where the fault most likely is.
    assert ">" in asked["prompt"].split("innermost frame in Muxxy's code")[1].split("line that logged it")[0]
    [(_, body, _)] = tracker.created
    assert "Stop writing updates once the cap is reached" in body.split("## Fix")[1].split("## Tests")[0]
    assert filing.RAISED_AT in body and FRAMES[1] in body
    # The task may change the directory of the logging line and the one the exception was raised in.
    assert "Paths: src/meta_harness/planner, src/meta_harness/health" in body


def test_a_report_with_no_exception_keeps_the_frames_an_earlier_one_carried(conn):
    _seed(conn)
    _seen_again(conn, hours_ago=0.5, frames=FRAMES)
    store.ingest(
        conn, Events([problem(10, 0.2, "sig-loud", level="ERROR", logger="l", path="src/a.py", line=2)]), now=NOW
    )

    assert store.one(conn, "sig-loud", NOW)["row"]["frames"] == FRAMES


def test_a_filed_problem_the_sweep_now_calls_an_outage_offers_no_fix_and_its_issue_is_told_once(conn):
    _seed(conn)
    tracker = Tracker()
    _file(tracker, Emitted(), Model())
    # Filed with System health's label: the goal that watches it fixes it, and nobody is asked.
    assert store.one(conn, "sig-loud", NOW)["buttons"] == ["dismiss", "open_logs"]
    # Its newest report marks it no longer, and an outside system's outage is behind it.
    _seen_again(conn, hours_ago=0.2, named=["g-073fb2a27c1c"])
    store.refresh(conn, outage=lambda problem: True, now=NOW)

    shown = store.one(conn, "sig-loud", NOW)

    assert (shown["kind"], shown["state"]) == (rules.OUTAGE, rules.FILED)
    assert shown["buttons"] == ["dismiss", "open_logs"]
    with pytest.raises(
        store.Refused, match="now calls this problem an outage, and an issue gets System health's label"
    ):
        store.send(conn, "sig-loud", NOW)
    follow = lambda at: asyncio.run(filing.follow(tracker, at))  # noqa: E731
    # At its next update, a day after its filing, its issue is told, and never again while the kind holds.
    assert follow(NOW + timedelta(hours=25)) == 1
    [(ref, said)] = tracker.comments
    assert ref == "jira:VL-100" and "now calls this problem an outage" in said
    assert "starts no fix on this issue" in said
    assert follow(NOW + timedelta(hours=50)) == 0 and len(tracker.comments) == 1


def test_an_issue_told_before_kinds_were_kept_was_filed_for_a_defect():
    told = {"priority": "high", "day": 30, "week": 30}
    now = {**told, "kind": rules.DEFECT}
    assert filing.news(told, now) is None
    assert filing.news(told, {**now, "kind": rules.SETUP}) == filing.KIND
    assert filing.news({**told, "kind": rules.SETUP}, {**now, "kind": rules.SETUP}) is None
    # Back to a defect is said too, since a fix can start again.
    assert filing.news({**told, "kind": rules.OUTAGE}, now) == filing.KIND
    assert "a defect in Muxxy again" in filing.NOW_CALLED[rules.DEFECT]


def test_a_filed_problem_whose_issue_is_gone_is_filed_again_only_while_it_is_a_defect(conn):
    _seed(conn)
    tracker = Tracker()
    _file(tracker, Emitted(), Model())
    conn.execute("UPDATE planner.health_problem SET issue_missing_at = %s, kind = %s", (NOW, rules.SETUP))

    assert "file_issue" not in store.one(conn, "sig-loud", NOW)["buttons"]
    with pytest.raises(
        store.Refused, match="now calls this problem a setup problem, and an issue is filed only for a defect"
    ):
        _file(tracker, Emitted(), Model())
