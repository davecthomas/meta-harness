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
    own = "https://github.com/organizations/acme/settings/apps/muxxy/permissions"
    assert destination.button("github_app", own) == {"label": "Open the GitHub App", "href": own}
    assert destination.button("users") == {"label": "Open Users", "to": "/sysadmin/users"}
    # The deployment's environment has no page to open: the card's words say what to set.
    assert problems.FIX_AT.match("environment:MH_SERVICE_KEY")
    assert destination.button("environment:MH_SERVICE_KEY") is None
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
    # Version 6 keeps both, and says where the exception a record carried was raised.
    newest = next(t for t in types.REGISTRY if t.name == "service_problem" and t.schema_version == 6)
    assert {"fix_at", "frames"} <= set(newest.json_schema["properties"])
    assert "outside" in newest.json_schema["properties"]["mark"]["enum"]
    observation = types.by_key()[(problems.EVENT, 7)]
    assert {"first_at", "last_at", "source_id", "observation_id"} <= set(observation.json_schema["required"])
    assert problems.VERSION == 7


def test_the_github_app_button_opens_the_page_of_the_app_the_problem_is_about():
    pages = {"acme": "https://github.com/organizations/acme/settings/apps/muxxy/permissions"}
    card = {"kind": rules.SETUP, "buttons": ["open_logs"], "message": "acme/web: the GitHub App lacks a permission"}
    destination.apply(card, "github_app", pages)
    assert card["open_fix"] == {"label": "Open the GitHub App", "href": pages["acme"]}

    two = {**pages, "octo": "https://github.com/settings/apps/octo-bot/permissions"}
    theirs = {"kind": rules.SETUP, "buttons": [], "message": "octo/api: the GitHub App lacks a permission"}
    destination.apply(theirs, "github_app", two)
    assert theirs["open_fix"]["href"] == two["octo"]
    # Several Apps and a message that names none of their owners: the page that lists a person's Apps.
    unnamed = {"kind": rules.SETUP, "buttons": [], "message": "the GitHub App lacks a permission"}
    destination.apply(unnamed, "github_app", two)
    assert unnamed["open_fix"]["href"] == destination.GITHUB_APP


def test_an_environment_setting_gets_no_button_and_keeps_its_card(monkeypatch):
    card = {"kind": rules.SETUP, "buttons": ["open_logs"], "recommended": "", "why_first": ""}
    destination.apply(card, "environment:MH_GITHUB_APPS")
    assert card == {"kind": rules.SETUP, "buttons": ["open_logs"], "recommended": "", "why_first": ""}


def test_the_apps_pages_are_read_once_an_hour_and_a_failed_read_leaves_the_general_page(monkeypatch, caplog):
    monkeypatch.setattr(destination, "_pages", None)
    asked: list[int] = []
    clock = [0.0]

    def read() -> dict[str, str]:
        asked.append(1)
        return {"acme": "https://github.com/settings/apps/muxxy/permissions"}

    assert destination.app_pages(read, lambda: clock[0]) == {
        "acme": "https://github.com/settings/apps/muxxy/permissions"
    }
    clock[0] = destination.PAGES_SECONDS - 1
    destination.app_pages(read, lambda: clock[0])
    assert len(asked) == 1, "kept for the hour"
    clock[0] = destination.PAGES_SECONDS + 1

    def failing() -> dict[str, str]:
        raise RuntimeError("GitHub did not answer")

    with caplog.at_level(logging.WARNING):
        assert destination.app_pages(failing, lambda: clock[0]) == {}
    assert problems.mark(caplog.records[-1]) == "outside"
    assert destination.app_pages(read, lambda: clock[0] + 1) == {}, "a failed read is not repeated at once"
