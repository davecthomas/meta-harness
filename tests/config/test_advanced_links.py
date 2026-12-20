"""Every message that names an Advanced setting says a sysadmin can change it, by the field's name on the Advanced
tab, and brings that field's key to the console by its own path, so a sysadmin's link opens the field (rules 11
and 12 of docs/specs/advanced-settings.md). No model, database or outside system is called."""

import inspect
import logging
from decimal import Decimal

import pytest

from meta_harness import errors, problems, said, spend
from meta_harness.config import advanced
from meta_harness.health import checks, destination, rules
from meta_harness.planner import actions, narratives, next_steps, overview
from meta_harness.run_service import activities
from meta_harness.run_service import writing  # noqa: F401 - registers the writing pass's limit

# Each message a sysadmin's setting gives, with the setting it names.
MESSAGES = {
    "the model-calls cap": (spend._limits["model calls"].raise_it, "model_calls_day_usd"),
    "the narratives cap, on a model call": (spend._limits["narratives"].raise_it, "narratives_max_usd"),
    "the narratives cap, on a narrative": (narratives.CAP_SAID, "narratives_max_usd"),
    "narratives turned off": (narratives.OFF_SAID, "narratives_enabled"),
    "the narratives cap, on suggestions": (next_steps.CAP_SAID, "narratives_max_usd"),
    "suggestions turned off": (next_steps.OFF_SAID, "narratives_enabled"),
    "the Overview's cap": (overview.RAISE_CAP, "overview_max_usd"),
    "the writing pass's cap": (spend._limits["writing pass"].raise_it, "writing_pass_day_usd"),
    "a run's disk stop": (said.KINDS["run_disk_limit"].next, "disk_per_run_gb"),
}


@pytest.mark.parametrize("name", MESSAGES)
def test_each_message_says_a_sysadmin_can_change_the_field_by_its_name(name: str):
    text, key = MESSAGES[name]
    assert advanced.named(text) == key, text
    for old in ("Configuration, Planning", "MH_MODEL_CALLS_DAY_USD", "RUN_DISK_LIMIT_GB", "config/planner.json"):
        assert old not in text


def test_the_run_services_own_disk_stop_names_the_field():
    source = inspect.getsource(activities)
    assert "A sysadmin can raise Disk per run" in source and "raise RUN_DISK_LIMIT_GB" not in source


def test_a_name_that_starts_another_is_not_taken_for_it():
    assert advanced.named("A sysadmin can turn on Narratives and What's left suggestions.") == "narratives_enabled"
    assert advanced.named("A sysadmin can raise Daily cap on narratives and What's left suggestions.") == (
        "narratives_max_usd"
    )
    assert advanced.named("Raise Disk per run.") == "", "only the words rule 11 gives name a field"


def test_each_limit_that_names_a_field_names_its_page_and_its_key():
    named = [rule for rule in spend.limits() if rule.fix_field]
    assert {rule.name for rule in named} >= {"model calls", "narratives", "writing pass"}
    for rule in named:
        assert rule.fix_at == advanced.PLACE, "a reached cap names the page alone, never a setting that fell back"
        assert rule.fix_field in advanced.SETTINGS
        assert advanced.named(rule.raise_it) == rule.fix_field


def test_a_reached_limit_carries_its_field_to_the_answer():
    rule = spend._limits["writing pass"]
    over = spend.OverLimit(rule, Decimal("20"), Decimal("20"))
    assert (over.fix_at, over.fix_field) == ("config:advanced", "writing_pass_day_usd")
    answer = errors.body(over, str(over))
    assert answer["fix_at"] == "config:advanced" and answer["fix_field"] == "writing_pass_day_usd"
    assert answer["kind"] == errors.SETTING and "A sysadmin can raise Daily cap on the writing pass" in answer["detail"]


def test_an_error_that_names_no_field_answers_as_before():
    assert errors.body(errors.OutsideError("GitHub did not answer."), "GitHub did not answer.") == {
        "detail": "GitHub did not answer.",
        "kind": errors.OUTSIDE,
        "error": "OutsideError",
    }


def test_the_overviews_cap_is_a_setting_error_that_names_its_field():
    over = overview.OverLimit(Decimal("1.00"), Decimal("1.00"))
    assert isinstance(over, errors.SettingError)
    assert str(over).endswith("A sysadmin can raise Daily cap on each person's Overview.")
    assert errors.body(over, str(over))["fix_field"] == "overview_max_usd"


def test_a_logged_reached_cap_is_a_setup_problem_at_the_advanced_page():
    over = spend.OverLimit(spend._limits["narratives"], Decimal("1"), Decimal("1"))
    record = logging.LogRecord(
        "meta_harness.planner", logging.WARNING, "/a/meta_harness/x.py", 7, "not written: %s", (over,), None
    )
    record.__dict__["problem"] = "outside"
    assert problems.mark(record) == "setup" and problems.fix_at(record) == "config:advanced"


def _disk_stopped() -> dict:
    return {
        "id": "t-4",
        "name": "Add a cache",
        "repo": "o/r",
        "status": "failed",
        "status_reason": "Muxxy stopped the run because it used 11 GB of disk.",
        "reason_kind": "run_disk_limit",
        "reason_facts": {"cause": "DiskLimit"},
    }


def test_a_disk_stop_brings_its_field_through_the_tasks_need():
    goal = {"id": "g-1", "label": "mh:x", "status": "active", "auto_merge": False}
    link = {"ref": "mh:i-4", "state": "open", "task_id": "t-4"}
    [need] = actions.for_goal(goal, [link], [_disk_stopped()])
    assert need["task_id"] == "t-4" and need["fix_field"] == "disk_per_run_gb"
    # Another stop names no field.
    other = {**_disk_stopped(), "reason_kind": "run_error", "reason_facts": {"cause": "max_turns"}}
    assert all("fix_field" not in need for need in actions.for_goal(goal, [link], [other]))


def test_muxxy_healths_button_opens_the_field_a_problem_names():
    assert destination.button("config:advanced", field="disk_per_run_gb") == {
        "label": "Open the settings",
        "to": "/config?kind=advanced&field=disk_per_run_gb",
    }
    assert destination.button("config:planning", field="disk_per_run_gb") == {
        "label": "Open the settings",
        "to": "/config?kind=planning",
    }

    def opened(fix_at: str, message: str) -> str:
        problem = {"kind": rules.SETUP, "buttons": ["dismiss"], "message": message}
        destination.apply(problem, fix_at)
        return problem["open_fix"]["to"]

    capped = "The spend limit on the writing pass is reached. A sysadmin can raise Daily cap on the writing pass."
    assert opened("config:advanced", capped) == "/config?kind=advanced&field=writing_pass_day_usd"
    assert opened("config:advanced.disk_per_run_gb", "anything") == "/config?kind=advanced&field=disk_per_run_gb"
    assert opened("config:advanced", "A setting Muxxy cannot use.") == "/config?kind=advanced"


def test_a_reached_cap_stays_open_on_muxxy_health_until_it_is_dealt_with():
    """System health calls a setting fixed once its dotted place leaves the fallback list. A reached cap names the
    page alone, so no such check closes it: it is judged by when it was last seen."""
    capped = {"kind": rules.SETUP, "fix_at": "config:advanced", "message": spend._limits["model calls"].raise_it}
    assert checks.setting(capped) == ""
    check = checks.checker(lambda: {}, lambda: set())
    assert check(capped) is None
    assert check({**capped, "fix_at": "config:advanced.disk_per_run_gb"}) == rules.CauseCheck(False, checks.SET_RIGHT)
