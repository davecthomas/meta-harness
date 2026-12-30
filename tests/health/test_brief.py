"""Muxxy Health in brief: which problems it counts, and how it adds them up (health/brief.py)."""

from typing import Any

from meta_harness.health import brief, rules


def _problem(signature: str, **more: Any) -> dict[str, Any]:
    """A problem with the fields of the Health page's row that the brief reads."""
    return {
        "signature": signature, "kind": rules.DEFECT, "state": rules.SEEN, "service": "planner", "applies": True,
        "message": "a line", "fix_at": None, "check": None, "last_seen": "2026-12-20T10:00:00+00:00", **more,
    }  # fmt: skip


def test_problems_of_one_service_and_state_are_one_line_with_the_newest_time():
    found = brief.lines(
        [
            _problem("a", state=rules.SUGGESTED),
            _problem("b", last_seen="2026-12-21T10:00:00+00:00"),
            _problem("c", state=rules.FIXING),
            _problem("d", service="tasks"),
        ]
    )
    # One suggested for a fix has none yet, so it counts with the one only seen.
    assert found == [
        {"kind": "defect", "service": "planner", "state": "seen", "last_seen": "2026-12-21T10:00:00+00:00", "count": 2},
        {
            "kind": "defect",
            "service": "planner",
            "state": "fixing",
            "last_seen": "2026-12-20T10:00:00+00:00",
            "count": 1,
        },
        {"kind": "defect", "service": "tasks", "state": "seen", "last_seen": "2026-12-20T10:00:00+00:00", "count": 1},
    ]


def test_the_lines_that_logged_one_wrong_setting_count_once_and_name_no_service():
    found = brief.lines(
        [
            _problem("a", kind=rules.SETUP, fix_at="config:trackers"),
            _problem("b", kind=rules.SETUP, fix_at="config:trackers", service="tasks"),
            _problem("c", kind=rules.SETUP, fix_at="env:MH_JIRA_TOKEN"),
            _problem("d", kind=rules.SETUP),
        ]
    )
    assert [(line["service"], line["count"]) for line in found] == [("", 3)]


def test_what_is_no_fault_to_fix_in_muxxy_now_is_left_out():
    assert (
        brief.lines(
            [
                _problem("dismissed", state=rules.DISMISSED),
                _problem("fixed", state=rules.VERIFIED),
                _problem("gone", applies=False),
                _problem("no fault", check={"verdict": rules.NOT_A_BUG}),
                _problem("another system's", kind=rules.OUTAGE),
                _problem("a task's own", kind=rules.WORK),
                _problem("a deploy's", kind=rules.DEPLOY),
            ]
        )
        == []
    )
