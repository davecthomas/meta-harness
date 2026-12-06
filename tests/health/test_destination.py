# Created by the meta-harness in run t-7a5b526a44d8:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Where a setup problem is fixed: the destination a log call names, its button, and the event that carries it."""

import logging

from meta_harness import problems
from meta_harness.events import types
from meta_harness.health import destination, rules


def _record(**extra: object) -> logging.LogRecord:
    record = logging.LogRecord("meta_harness.x", logging.WARNING, "/a/meta_harness/x.py", 7, "msg %s", ("v",), None)
    record.__dict__.update(extra)
    return record


def test_a_setup_problem_logged_with_a_destination_sends_it():
    sent: list[tuple[str, dict]] = []
    reporter = problems.Reporter("planner", lambda event, payload, **kw: sent.append((event, payload)))
    reporter.emit(_record(problem="setup", fix_at="config:system_health"))
    assert sent[0][1]["fix_at"] == "config:system_health"


def test_one_logged_without_a_destination_sends_none():
    sent: list[tuple[str, dict]] = []
    reporter = problems.Reporter("planner", lambda event, payload, **kw: sent.append((event, payload)))
    reporter.emit(_record(problem="setup"))
    reporter.emit(_record(problem="defect", fix_at="github_app"))
    reporter.emit(_record(problem="setup", fix_at="javascript:alert(1)"))
    assert all("fix_at" not in payload for _, payload in sent)


def test_the_button_of_each_destination():
    assert destination.button("config:system_health") == {
        "label": "Open the settings",
        "to": "/config?kind=system_health",
    }
    assert destination.button("github_app") == {"label": "Open the GitHub App", "href": destination.GITHUB_APP}
    assert destination.button("https://example.com/x") == {"label": "Open the page", "href": "https://example.com/x"}
    assert destination.button(None) is None
    assert destination.button("http://example.com") is None


def test_a_setup_card_gets_the_button_first_and_recommended_and_another_card_keeps_its_own():
    card = {"kind": rules.SETUP, "buttons": ["dismiss", "open_logs"], "recommended": "dismiss", "why_first": "x"}
    destination.apply(card, "config:system_health")
    assert card["buttons"] == ["open_fix", "dismiss", "open_logs"]
    assert card["recommended"] == "open_fix"
    assert card["open_fix"]["to"] == "/config?kind=system_health"
    plain = {"kind": rules.SETUP, "buttons": ["dismiss"], "recommended": "dismiss", "why_first": ""}
    destination.apply(plain, None)
    assert plain == {"kind": rules.SETUP, "buttons": ["dismiss"], "recommended": "dismiss", "why_first": ""}
    defect = {"kind": rules.DEFECT, "buttons": ["dismiss"], "recommended": "dismiss", "why_first": ""}
    destination.apply(defect, "github_app")
    assert "open_fix" not in defect


def test_the_registered_schemas_hold_version_4_beside_the_older_ones():
    versions = {t.schema_version for t in types.REGISTRY if t.name == "service_problem"}
    assert {1, 2, 3, 4} <= versions
    newest = next(t for t in types.REGISTRY if t.name == "service_problem" and t.schema_version == 4)
    assert "fix_at" in newest.json_schema["properties"]
    # Version 5 keeps fix_at, and its mark may say outside (VL-15329).
    sent = next(t for t in types.REGISTRY if t.name == "service_problem" and t.schema_version == 5)
    assert "fix_at" in sent.json_schema["properties"]
    assert "outside" in sent.json_schema["properties"]["mark"]["enum"]
    assert problems.VERSION == 5
