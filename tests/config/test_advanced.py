"""The Advanced settings: one list declares each setting, its check holds each to its range, a reader gets the
document's value or the default, and a stored value the check refuses falls back without stopping a service."""

import json
import logging
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from meta_harness import fallback
from meta_harness.config import advanced, kinds, store
from meta_harness.run_service.paths import REPO_ROOT

pytestmark = pytest.mark.console_source

# The console's list of the same settings, which the Advanced tab draws.
CONSOLE_LIST = Path(__file__).parents[2] / "console/src/features/config/advanced.ts"

POLICY = json.loads((REPO_ROOT / "config" / "task_policy.json").read_text())
SHIPPED_SIZES = POLICY["max_usd_by_size"]


@pytest.fixture(autouse=True)
def nothing_fell_back(monkeypatch):
    """Each test starts with no setting fallen back, and records the reports it would send again."""
    sent: list[dict] = []
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", lambda: sent.append(dict(fallback.DEFAULTED)))
    monkeypatch.setattr(advanced, "_LEFT_OUT", set())
    return sent


def _documents(monkeypatch, documents: dict[str, dict]) -> None:
    """Makes the services read these documents, by kind, as they would read the active versions."""
    monkeypatch.setattr(store, "current_document", lambda kind: documents.get(kind, {}))


def test_every_setting_declares_a_type_a_section_and_a_default_source():
    assert advanced.SETTINGS, "the list has settings"
    for key, setting in advanced.SETTINGS.items():
        assert setting.key == key
        assert setting.type in advanced.TYPES, key
        assert setting.section in advanced.SECTIONS, key
        assert setting.source in advanced.SOURCES, key
        assert setting.label, key
        if setting.type == advanced.SIZES:
            assert setting.each in advanced.TYPES and setting.each != advanced.SIZES, key
        assert setting.falls_to in ("", *advanced.SETTINGS), key
        assert set(setting.reads) <= set(kinds.KINDS), key
    assert set(advanced.MOVED) <= set(advanced.SETTINGS)


def test_the_advanced_kind_comes_after_the_kinds_its_first_version_reads():
    # Its first version copies settings from Planning and Task policy, so it comes after both: last, as its tab is.
    names = list(kinds.KINDS)
    assert names.index("advanced") > max(names.index("planning"), names.index("task_policy"))
    assert names[-1] == "advanced"
    assert kinds.KINDS["advanced"].title == "Advanced"


def test_the_console_lists_the_same_settings_with_the_same_names_and_sections():
    """The Advanced tab draws its fields from the console's list (advanced.ts): each setting the service declares
    is there, under its section, with the name the service's messages use."""
    section, found = "", []
    for line in CONSOLE_LIST.read_text(encoding="utf-8").splitlines():
        if match := re.search(r'key: "(\w+)", title: "', line):
            section = match.group(1)
        elif match := re.search(r'\{ key: "(\w+)", label: "([^"]+)", type: "(\w+)"', line):
            found.append((section, match.group(1), match.group(2), match.group(3)))
    declared = [(s.section, s.key, s.label, s.type) for s in advanced.SETTINGS.values()]
    assert found == declared


def test_the_console_knows_which_size_the_auto_scaling_reason_is_about():
    """That reason names no setting's key, so the console finds the field by how the reason starts (`refused`)."""
    [(key, start)] = re.findall(r'key: "(\w+)".*refused: "([^"]+)"', CONSOLE_LIST.read_text(encoding="utf-8"))
    assert key == "autoscale_floor" and advanced.PICK_FLOOR.startswith(start)


def test_the_console_says_what_the_empty_field_of_a_choice_with_no_default_means():
    """An empty choice reads as its default (`empty` in advanced.ts), so one with none needs a word of its own."""
    words = dict(re.findall(r'key: "(\w+)".*empty: "([^"]+)"', CONSOLE_LIST.read_text(encoding="utf-8")))
    choices = [setting for setting in advanced.SETTINGS.values() if setting.type == advanced.CHOICE]
    assert set(words) == {setting.key for setting in choices if setting.default() is None}


def test_a_reader_gets_the_documents_value_else_the_default(monkeypatch):
    _documents(monkeypatch, {"advanced": {}, "task_policy": {}})
    assert advanced.value("default_task_usd") == Decimal("10.00")
    assert advanced.value("max_usd_by_size") == {}

    _documents(monkeypatch, {"advanced": {"default_task_usd": "12.50", "max_usd_by_size": {"small": "4"}}})
    assert advanced.value("default_task_usd") == Decimal("12.50")
    assert advanced.value("max_usd_by_size") == {"small": Decimal("4")}
    assert fallback.DEFAULTED == {}


def test_the_check_holds_each_setting_to_its_range_and_names_it():
    others = {"task_policy": {"max_task_usd": "100.00"}}
    assert advanced.check({"max_usd_by_size": dict(SHIPPED_SIZES), "default_task_usd": "10.00"}, others) == []
    assert advanced.check({}, others) == []

    reasons = advanced.check(
        {
            "max_usd_by_size": {"small": "0", "medium": "x", "large": "150", "huge": "1"},
            "default_task_usd": "1200",
            "max_parallel": 4,
        },
        others,
    )
    assert reasons == [
        "max_parallel is not an Advanced setting. Remove it",
        'max_usd_by_size.small must be an amount above $0.00 and at most $100.00, such as "10.00"',
        'max_usd_by_size.medium must be an amount above $0.00 and at most $100.00, such as "10.00"',
        "max_usd_by_size.large is $150.00, above $100.00, the most one task may spend. Lower it, or raise Most one "
        "task may spend on Configuration, Task policy first",
        "max_usd_by_size: huge is not an issue size. Use small, medium or large",
        "default_task_usd is $1,200.00, above $1,000.00, the most any spend limit takes. Lower it",
    ]
    assert advanced.check({"max_usd_by_size": ["10.00"]}, others) == [
        "max_usd_by_size must be an object from issue size (small, medium, large) to an amount"
    ]
    for bad in (0, -1, True, "Infinity", float("nan"), None, [1]):
        assert advanced.check({"default_task_usd": bad}, others), bad
    not_an_object: Any = "not an object"
    assert advanced.check(not_an_object, others) == ["the Advanced settings must be an object of settings, by key"]


def test_a_size_limit_is_held_to_the_task_policys_ceiling_or_the_default_one():
    # The task policy's own ceiling, when usable, else the default of $100.
    assert advanced.check({"max_usd_by_size": {"large": "150"}}, {"task_policy": {"max_task_usd": "500"}}) == []
    assert advanced.check({"max_usd_by_size": {"large": "150"}}, {"task_policy": {}})
    assert advanced.check({"max_usd_by_size": {"large": "150"}}, {"task_policy": {"max_task_usd": "nope"}})
    assert advanced.check({"max_usd_by_size": {"large": "40"}}, {"task_policy": {"max_task_usd": "30"}}) == [
        "max_usd_by_size.large is $40.00, above $30.00, the most one task may spend. Lower it, or raise Most one task "
        "may spend on Configuration, Task policy first"
    ]
    # The limit with no size is never refused for passing the ceiling: Muxxy holds it there.
    assert advanced.check({"default_task_usd": "500"}, {"task_policy": {"max_task_usd": "30"}}) == []


def test_the_task_policy_refuses_a_ceiling_below_a_size_limit_on_advanced_naming_it():
    policy = {**POLICY, "max_task_usd": "30"}
    profiles = kinds.seed_profiles()
    one = kinds.check_task_policy(policy, {"profiles": profiles, "advanced": {"max_usd_by_size": {"large": "40"}}})
    assert one == [
        "max_task_usd is $30.00, below the $40.00 spend limit of a large task on the Advanced tab. Lower Task spend "
        "limit by size there first, or keep max_task_usd at $40.00 or more"
    ]
    two = kinds.check_task_policy(
        policy, {"profiles": profiles, "advanced": {"max_usd_by_size": {"small": "5", "medium": "35", "large": "40"}}}
    )
    assert two == [
        "max_task_usd is $30.00, below the spend limits of medium ($35.00) and large ($40.00) tasks on the Advanced "
        "tab. Lower Task spend limit by size there first, or keep max_task_usd at $40.00 or more"
    ]
    # Left out, the ceiling is the default $100.
    left_out = {k: v for k, v in POLICY.items() if k != "max_task_usd"}
    assert kinds.check_task_policy(left_out, {"profiles": profiles, "advanced": {"max_usd_by_size": {"large": "150"}}})
    assert kinds.check_task_policy(policy, {"profiles": profiles, "advanced": {"default_task_usd": "500"}}) == []
    assert kinds.check_task_policy(policy, {"profiles": profiles, "advanced": {}}) == []
    # A reader of the stored policy checks it alone.
    assert kinds.check_task_policy(policy, None, fits_vm=False, stored=True) == []


def test_a_refused_stored_value_falls_back_says_so_once_and_clears_when_fixed(monkeypatch, caplog, nothing_fell_back):
    documents = {"advanced": {"default_task_usd": "0"}, "task_policy": {}}
    _documents(monkeypatch, documents)
    with caplog.at_level("ERROR", logger="meta_harness.settings"):
        assert advanced.value("default_task_usd") == Decimal("10.00")
        assert advanced.value("default_task_usd") == Decimal("10.00")
    assert fallback.DEFAULTED["advanced.default_task_usd"] == {
        "setting": "advanced.default_task_usd",
        "value": '"0"',
        "default": "$10.00",
        "fix": "Save a value for Task spend limit with no size on Configuration, Advanced. It applies at once, with "
        "no restart",
    }
    [logged] = [r for r in caplog.records if "advanced" in r.getMessage().lower()]
    assert logged.fix_at == "config:advanced.default_task_usd" and logged.problem == "setup"
    assert len(nothing_fell_back) == 1, "the report is sent again once"

    documents["advanced"] = {"default_task_usd": "15.00"}
    assert advanced.value("default_task_usd") == Decimal("15.00")
    assert fallback.DEFAULTED == {} and nothing_fell_back[-1] == {}, "a saved value clears it with no restart"


def test_a_size_the_check_refuses_reads_as_left_out_and_the_others_are_kept(monkeypatch):
    _documents(monkeypatch, {"advanced": {"max_usd_by_size": {"small": "5", "large": "150"}}, "task_policy": {}})
    assert advanced.value("max_usd_by_size") == {"small": Decimal("5")}
    entry = fallback.DEFAULTED["advanced.max_usd_by_size"]
    assert entry["default"] == "the task spend limit with no size for each size it cannot use"
    assert "Task spend limit by size" in entry["fix"]


def test_an_unreadable_document_answers_the_default(monkeypatch):
    def broken(kind):
        raise RuntimeError("the database is down")

    monkeypatch.setattr(store, "current_document", broken)
    assert advanced.value("default_task_usd") == Decimal("10.00")
    assert advanced.value("max_usd_by_size") == {}


def test_startup_reads_every_setting_and_never_stops_for_a_bad_one(monkeypatch):
    _documents(monkeypatch, {"advanced": {"default_task_usd": "lots", "max_usd_by_size": "big"}, "task_policy": {}})
    advanced.check_settings()
    assert set(fallback.DEFAULTED) == {"advanced.default_task_usd", "advanced.max_usd_by_size"}
    report = fallback.checked("planner")["defaulted"]
    assert {item["setting"] for item in report} == {"advanced.default_task_usd", "advanced.max_usd_by_size"}

    _documents(monkeypatch, {"advanced": {"default_task_usd": "12.00"}, "task_policy": {}})
    advanced.check_settings()
    assert fallback.DEFAULTED == {}


def _sizes(document: dict) -> dict:
    """The size limits of a seed, without the other settings it copies from the task policy."""
    return {key: value for key, value in document.items() if key == "max_usd_by_size"}


def test_the_seed_copies_each_size_holds_one_above_the_ceiling_and_leaves_out_and_logs_one_it_cannot_use(
    monkeypatch, caplog
):
    settled = {
        "task_policy": {**POLICY, "max_usd_by_size": {"small": "4.00", "medium": "9.00"}},
        "planning": {},
        "machine_prices": {},
    }
    monkeypatch.setattr(store, "settled_document", lambda kind: settled[kind])
    assert _sizes(advanced.seed()) == {"max_usd_by_size": {"small": "4.00", "medium": "9.00"}}

    # Above the most one task may spend: held to it, as a task's limit always was.
    settled["task_policy"] = {**POLICY, "max_task_usd": "30", "max_usd_by_size": {"small": "4.00", "large": "40"}}
    with caplog.at_level("WARNING", logger="meta_harness.settings"):
        assert _sizes(advanced.seed()) == {"max_usd_by_size": {"small": "4.00", "large": "30.00"}}
        assert _sizes(advanced.seed()) == {"max_usd_by_size": {"small": "4.00", "large": "30.00"}}
    [held] = [r for r in caplog.records if "nearest value their check takes" in r.getMessage()]
    assert "max_usd_by_size" in held.getMessage() and "Task spend limit by size" in held.getMessage()
    assert held.levelno == logging.WARNING and held.fix_at == "config:advanced"

    # Not an amount at all: left out and logged, so that size takes its default.
    caplog.clear()
    settled["task_policy"] = {**POLICY, "max_usd_by_size": {"small": "4.00", "large": "lots"}}
    with caplog.at_level("WARNING", logger="meta_harness.settings"):
        assert _sizes(advanced.seed()) == {"max_usd_by_size": {"small": "4.00"}}
    [logged] = [r for r in caplog.records if "left out" in r.getMessage()]
    assert '"large": "lots"' in logged.getMessage() and '"small"' not in logged.getMessage()

    settled["task_policy"] = {**POLICY, "max_usd_by_size": {"large": "lots"}}
    assert _sizes(advanced.seed()) == {}

    settled["task_policy"] = {k: v for k, v in POLICY.items() if k != "max_usd_by_size"}
    assert _sizes(advanced.seed()) == {}


def test_the_seed_copies_every_moved_value_from_where_it_lived_and_leaves_out_one_its_check_refuses(
    monkeypatch, caplog
):
    planning = {
        "max_split_parts": 5,
        "max_new_tasks": 0,
        "narratives": {"max_usd": "2.50", "enabled": False, "personas": {}},
        "overview": {"max_usd": "3.00", "min_seconds": 600},
        "adversarial_review": {"max_usd": "6.00", "max_rounds": 3},
        "updates": {"min_seconds": 120},
    }
    policy = {**POLICY, "merge_wait_minutes": 0, "closed_run_days": 4, "max_turns_by_size": {"small": 50}}
    settled = {"task_policy": policy, "planning": planning, "machine_prices": {}}
    monkeypatch.setattr(store, "settled_document", lambda kind: settled[kind])
    with caplog.at_level("WARNING", logger="meta_harness.settings"):
        seeded = advanced.seed()
    assert seeded["max_split_parts"] == 5 and seeded["narratives_max_usd"] == "2.50"
    assert seeded["narratives_enabled"] is False and "narrative_readers" not in seeded, "an empty object: the default"
    assert (seeded["overview_max_usd"], seeded["overview_min_seconds"]) == ("3.00", 600)
    assert (seeded["review_max_usd"], seeded["plan_review_rounds"]) == ("6.00", 3)
    assert seeded["updates_min_seconds"] == 120
    assert (seeded["merge_wait_minutes"], seeded["closed_run_days"]) == (0, 4)
    assert seeded["max_turns_by_size"] == {"small": 50}
    assert "max_new_tasks" not in seeded, "0 is outside its range: left out, so the default applies"
    assert any("max_new_tasks" in r.getMessage() and "left out" in r.getMessage() for r in caplog.records)
    assert not advanced.check(seeded), "every value the seed copies, the check takes"


def test_where_services_read_files_the_document_is_built_from_the_task_policy_file(monkeypatch):
    monkeypatch.delenv("MH_CONFIG_SOURCE", raising=False)
    built = store.current_document("advanced")
    assert built["max_usd_by_size"] == SHIPPED_SIZES
    assert set(built) <= set(advanced.MOVED) and not advanced.check(built), "what moved, from config/ files"
    assert advanced.value("max_usd_by_size") == {size: Decimal(v) for size, v in SHIPPED_SIZES.items()}
    assert advanced.value("default_task_usd") == Decimal("10.00")


def test_the_size_limit_reader_and_the_limit_with_no_size(monkeypatch):
    from meta_harness import overrides

    monkeypatch.setattr(overrides, "current", lambda: {})
    _documents(
        monkeypatch,
        {"advanced": {"max_usd_by_size": {"small": "4", "medium": "25.00"}}, "task_policy": {"max_task_usd": "20"}},
    )
    assert store.max_usd_for_size("small") == "4"
    assert store.max_usd_for_size("medium") is None, "above the ceiling: none, so the task is not refused"
    assert store.max_usd_for_size("large") is None, "left out: the task takes the limit with no size"
    assert store.max_usd_for_size(None) is None

    _documents(monkeypatch, {"advanced": {"default_task_usd": "15.00"}, "task_policy": {"max_task_usd": "100"}})
    assert advanced.no_size_limit() == Decimal("15.00")
    _documents(monkeypatch, {"advanced": {"default_task_usd": "500.00"}, "task_policy": {"max_task_usd": "40"}})
    assert advanced.no_size_limit() == Decimal("40"), "held to the most one task may spend"


def test_a_run_with_no_limit_of_its_own_takes_the_limit_with_no_size_held_to_the_ceiling(monkeypatch):
    from meta_harness.run_service import task_activities

    monkeypatch.setattr(store, "budget_policy", lambda fresh=False: "block")
    _documents(monkeypatch, {"advanced": {"default_task_usd": "12.50"}, "task_policy": {"max_task_usd": "100"}})
    assert task_activities._spend_limit({"max_usd": None}) == "12.50"
    assert task_activities._spend_limit({"max_usd": "30.00"}) == "30.00"
    _documents(monkeypatch, {"advanced": {"default_task_usd": "300.00"}, "task_policy": {"max_task_usd": "80"}})
    assert task_activities._spend_limit({"max_usd": None}) == "80.00"


def test_the_served_defaults_and_ranges_by_key():
    served = advanced.served({}, {"task_policy": {"max_task_usd": "50.00"}})
    assert served["default_task_usd"] == {
        "type": "amount",
        "section": "spending",
        "default": "10.00",
        "least": "0.00",
        "above": True,
        "most": "1000.00",
    }
    assert served["max_usd_by_size"] == {
        "type": "sizes",
        "section": "spending",
        "each": "amount",
        "sizes": ["small", "medium", "large"],
        "default": {"small": "10.00", "medium": "10.00", "large": "10.00"},
        "falls_to": "default_task_usd",
        "least": "0.00",
        "above": True,
        "most": "50.00",
    }
    # A size left out takes the limit with no size the document sets, held to the ceiling.
    held = advanced.served({"default_task_usd": "75.00"}, {"task_policy": {"max_task_usd": "50.00"}})
    assert held["max_usd_by_size"]["default"] == {"small": "50.00", "medium": "50.00", "large": "50.00"}


def test_every_type_the_list_may_hold_is_checked(monkeypatch):
    """A later setting of any type is one entry in the list: the check already holds each type to its range."""
    from meta_harness.config.advanced import Setting

    def setting(key: str, kind: str, **more) -> Setting:
        return Setting(key=key, section="timing", type=kind, label=key, default=lambda: None, source="constant", **more)

    tried = {
        advanced.WHOLE_DOLLARS: (
            setting("a", advanced.WHOLE_DOLLARS, least=Decimal(1), most=lambda o: Decimal(1000)),
            5,
            5.5,
        ),
        advanced.WHOLE_NUMBER: (
            setting("b", advanced.WHOLE_NUMBER, least=Decimal(1), most=lambda o: Decimal(20)),
            8,
            21,
        ),
        advanced.DAYS: (setting("c", advanced.DAYS, least=Decimal(0), above=True, most=lambda o: Decimal(90)), 1.5, 0),
        advanced.PERCENT: (setting("d", advanced.PERCENT, least=Decimal(0), most=lambda o: Decimal(1000)), 10, -1),
        advanced.SECONDS: (setting("e", advanced.SECONDS, least=Decimal(0), above=True), 90, "90"),
        advanced.SWITCH: (setting("f", advanced.SWITCH), True, "yes"),
        advanced.TEXT: (setting("g", advanced.TEXT), "Created by Muxxy", 3),
        advanced.LABEL: (setting("h", advanced.LABEL), "security", "two\nlines"),
        advanced.READERS: (
            setting("i", advanced.READERS),
            {"product": {"label": "Product", "reader": "A product manager."}},
            {"product": {"label": ""}},
        ),
        advanced.SIZES: (
            setting("j", advanced.SIZES, each=advanced.WHOLE_NUMBER, least=Decimal(1)),
            {"small": 100, "large": 400},
            {"small": 0},
        ),
        advanced.CHOICE: (setting("k", advanced.CHOICE, choices=lambda o: ["one", "two"]), "two", "three"),
    }
    assert set(tried) | {advanced.AMOUNT} == set(advanced.TYPES)
    monkeypatch.setattr(advanced, "SETTINGS", {s.key: s for s, _, _ in tried.values()})
    for kind, (each, good, bad) in tried.items():
        assert advanced.check({each.key: good}) == [], kind
        [reason] = advanced.check({each.key: bad})
        assert reason.startswith(each.key), (kind, reason)
    assert advanced.check({"b": 21}) == ["b is 21, above 20. Lower it"]
    assert advanced.check({"d": -1}) == ["d must be a percent from 0% to 1,000%"]
    assert advanced.check({"e": 0}) == ["e must be a whole number of seconds above 0"]


def test_a_goals_resume_amount_counts_a_task_with_no_limit_at_the_limit_with_no_size(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from meta_harness.planner import budget_api

    seen: dict = {}

    @contextmanager
    def session(**kwargs):
        yield None

    monkeypatch.setattr(advanced, "no_size_limit", lambda: Decimal("12.50"))
    monkeypatch.setattr(budget_api.spend, "goal_costs", lambda *args, **kwargs: {})
    monkeypatch.setattr(budget_api.db, "session", session)
    monkeypatch.setattr(budget_api.store, "links", lambda conn, goal_id: [])
    monkeypatch.setattr(budget_api.budget, "worked_out", lambda *args: seen.setdefault("default", args[-1]))
    tasks = SimpleNamespace(list=lambda *args: [])

    budget_api.figures({"id": "g-1"}, tasks, SimpleNamespace(read=None))

    assert seen["default"] == Decimal("12.50")


def test_a_plans_figures_take_the_spend_limit_of_each_size_from_the_advanced_settings(monkeypatch):
    from meta_harness import overrides, owners
    from meta_harness.planner import plan_api

    monkeypatch.setattr(owners, "owner_of", lambda goal: "ana@example.com")
    monkeypatch.setattr(overrides, "of", lambda user: {"budgets": {"small": "2"}})
    _documents(
        monkeypatch,
        {"advanced": {"max_usd_by_size": {"small": "4.00", "large": "30.00"}}, "task_policy": {"max_parallel": 3}},
    )
    assert plan_api._limits({"id": "g-1"}) == ({"small": "2.00", "large": "30.00"}, 3)
    # What can start at once is the goal's own limit, unless the sandboxes at once are fewer.
    assert [plan_api._limits({"id": "g-1", "max_parallel": own})[1] for own in (2, 9)] == [2, 3]


def test_a_service_checks_only_the_settings_it_names(monkeypatch):
    _documents(monkeypatch, {"advanced": {"max_usd_by_size": {"small": "-1"}}, "task_policy": {}})
    advanced.check_settings(("default_task_usd",))
    assert fallback.DEFAULTED == {}


def test_a_save_of_a_kind_the_settings_read_checks_them_again(monkeypatch):
    documents = {"advanced": {"max_usd_by_size": {"small": "-1"}}, "task_policy": {}}
    _documents(monkeypatch, documents)
    advanced.check_settings()
    assert "advanced.max_usd_by_size" in fallback.DEFAULTED

    documents["advanced"] = {"max_usd_by_size": {"small": "4.00"}}
    advanced.saved("trackers")
    assert "advanced.max_usd_by_size" in fallback.DEFAULTED
    advanced.saved("advanced")
    assert fallback.DEFAULTED == {}


# A value each setting's check takes, and values it refuses, by key: a save of one changes what its reader gets on the
# next use, with no restart.
TAKEN = {
    "model_calls_day_usd": (250, 250),
    "narratives_max_usd": ("2.50", Decimal("2.50")),
    "overview_max_usd": ("3", Decimal("3")),
    "writing_pass_day_usd": ("12.00", Decimal("12.00")),
    "review_max_usd": ("6.00", Decimal("6.00")),
    "default_overage_percent": (25, 25),
    "max_split_parts": (12, 12),
    "max_new_tasks": (9, 9),
    "plan_review_rounds": (4, 4),
    "document_review_rounds": (3, 3),
    "narratives_enabled": (False, False),
    "narrative_readers": ({"exec": {"label": "Exec", "reader": "A leader."}},) * 2,
    "max_turns_by_size": ({"small": 50}, {"small": 50, "medium": 200, "large": 400}),
    "step_up_turns": (0, 0),
    "disk_per_run_gb": (20, 20),
    "closed_run_days": (5, 5),
    "failed_run_days": (0.5, Decimal("0.5")),
    "egress_check_run_days": (90, 90),
    "sandbox_services": (True, True),
    "autoscale_minutes": (15, 15),
    "autoscale_repeat_days": (1, 1),
    "autoscale_days": (7, Decimal("7")),
    "autoscale_spare_percent": (0, 0),
    "autoscale": (True, True),
    "added_servers_month_usd": (0, 0),
    "autoscale_ceiling": ("n2-highmem-32", "n2-highmem-32"),
    "autoscale_floor": ("e2-highmem-8", "e2-highmem-8"),
    "merge_wait_minutes": (0, 0),
    "file_headers": (False, False),
    "file_header_text": ("Made in $run_id by $candidate.", "Made in $run_id by $candidate."),
    "security_alert_label": ("", ""),
    "label_watch_seconds": (0, 0),
    "updates_min_seconds": (30, 30),
    "overview_min_seconds": (60, 60),
    "locale": ("de-DE", "de-DE"),
    "time_zone": ("Europe/Berlin", "Europe/Berlin"),
}
REFUSED = {
    "model_calls_day_usd": (0, 1001, 2.5, "100"),
    "narratives_max_usd": ("0", "1000.01", "lots"),
    "overview_max_usd": ("-1", "2000"),
    "writing_pass_day_usd": ("0", "1001"),
    "review_max_usd": ("0", "1000.50"),
    "default_overage_percent": (-1, 1001, 2.5),
    "max_split_parts": (0, 21, 2.5, True),
    "max_new_tasks": (0, -1, "5"),
    "plan_review_rounds": (0, 1.5),
    "document_review_rounds": (0, "2"),
    "narratives_enabled": ("yes", 1),
    "narrative_readers": ({}, {"x": {"label": "X"}}, "readers"),
    "max_turns_by_size": ({"small": 0}, {"huge": 5}, [1]),
    "step_up_turns": (-1, 2.5, "50"),
    "disk_per_run_gb": (0, 101, 1.5),
    "closed_run_days": (0, 91, "2", True),
    "failed_run_days": (-1, 100),
    "egress_check_run_days": (0, None),
    "sandbox_services": ("on", 0),
    "autoscale_minutes": (0, 61, 2.5, "10"),
    "autoscale_repeat_days": (0, 8, 1.5),
    "autoscale_days": (6, 91, 28.5, None),
    "autoscale_spare_percent": (-1, 101, 2.5, "15"),
    "autoscale": ("on", 1, None),
    "added_servers_month_usd": (-1, 1501, 300.5, "300", True),
    "autoscale_ceiling": (32, "the big one", "", None),
    "autoscale_floor": (["e2-highmem-8"], "E2 highmem 8"),
    "merge_wait_minutes": (-1, 1.5),
    "file_headers": ("true", None),
    "file_header_text": ("", "Made in $where.", "Cost $5", 5),
    "security_alert_label": ("has space", 5),
    "label_watch_seconds": (30, 3601, -1, 1.5),
    "updates_min_seconds": (0, -5, 1.5),
    "overview_min_seconds": (0, "300"),
    "locale": ("de_DE", "Klingon", "", 5),
    "time_zone": ("Mars/Base", "america/chicago", None),
}


def test_every_setting_of_this_slice_has_a_value_it_takes_and_values_it_refuses():
    mine = set(advanced.SETTINGS) - {"max_usd_by_size", "default_task_usd"}
    assert set(TAKEN) == set(REFUSED) == mine


@pytest.mark.parametrize("key", sorted(TAKEN))
def test_a_setting_reads_its_default_until_a_value_is_saved_then_the_value_on_the_next_use(key: str, monkeypatch):
    documents: dict[str, dict] = {"advanced": {}}
    _documents(monkeypatch, documents)
    default, _ = advanced.default_of(advanced.SETTINGS[key])
    assert advanced.value(key) == default
    given, read = TAKEN[key]
    documents["advanced"] = {key: given}
    assert advanced.check({key: given}) == [], given
    assert advanced.value(key) == read
    assert fallback.DEFAULTED == {}


def test_settings_read_together_come_from_one_read_or_are_all_their_defaults(monkeypatch):
    keys = ("autoscale", "autoscale_ceiling", "autoscale_spare_percent")
    saved = {"autoscale": True, "autoscale_ceiling": "n2-highmem-32", "autoscale_spare_percent": 0}
    read: list[str] = []

    def current(kind: str) -> dict:
        read.append(kind)
        if kind == "machine_prices" and len(read) > 2:
            raise RuntimeError("the database cannot be reached")
        return saved if kind == "advanced" else {}

    monkeypatch.setattr(store, "current_document", current)
    found, document = advanced.values(*keys)
    assert found == {key: advanced.resolved(advanced.SETTINGS[key], saved, {})[0] for key in keys}
    assert found["autoscale"] is True and found["autoscale_ceiling"] == "n2-highmem-32" and document == saved
    assert sorted(read) == ["advanced", "machine_prices"]
    # One document that cannot be read gives every default, never the saved switch beside a missing size.
    assert advanced.values(*keys) == (
        {"autoscale": False, "autoscale_ceiling": None, "autoscale_spare_percent": 15},
        None,
    )


@pytest.mark.parametrize("key", sorted(REFUSED))
def test_a_save_refuses_a_value_outside_a_settings_range_and_a_stored_one_reads_as_the_default(key, monkeypatch):
    documents: dict[str, dict] = {"advanced": {}}
    _documents(monkeypatch, documents)
    default, _ = advanced.default_of(advanced.SETTINGS[key])
    for bad in REFUSED[key]:
        reasons = advanced.check({key: bad})
        assert reasons and all(r.startswith(key) for r in reasons), (bad, reasons)
        documents["advanced"] = {key: bad}
        assert advanced.value(key) == default, bad
        assert f"advanced.{key}" in fallback.DEFAULTED


def test_the_defaults_come_from_where_each_setting_lived(monkeypatch):
    from meta_harness.planner import narratives, themes
    from meta_harness.run_service import provenance_headers, writing

    _documents(monkeypatch, {"advanced": {}})
    monkeypatch.setenv("MH_MODEL_CALLS_DAY_USD", "40")
    monkeypatch.setenv("RUN_DISK_LIMIT_GB", "7")
    monkeypatch.setenv("MH_SANDBOX_SERVICES", "postgres")
    monkeypatch.setenv("MH_LABEL_WATCH_SECONDS", "120")
    assert advanced.value("model_calls_day_usd") == 40 and advanced.value("disk_per_run_gb") == 7
    assert advanced.value("sandbox_services") is True and advanced.value("label_watch_seconds") == 120
    monkeypatch.setenv("MH_SANDBOX_SERVICES", "")
    assert advanced.value("sandbox_services") is False
    assert advanced.value("writing_pass_day_usd") == Decimal(writing.filed()["daily_max_usd"])
    assert advanced.value("file_headers") is bool(provenance_headers.settings()["enabled"])
    assert advanced.value("file_header_text") == provenance_headers.settings()["text"]
    assert advanced.value("security_alert_label") == themes.settings()["security_alerts"]
    assert advanced.value("narrative_readers") == narratives.READERS
    assert advanced.value("max_turns_by_size") == kinds.DEFAULT_MAX_TURNS
    assert advanced.value("document_review_rounds") == 2 and advanced.value("merge_wait_minutes") == 60


@pytest.mark.parametrize(
    ("variable", "key", "given", "held"),
    [
        ("MH_MODEL_CALLS_DAY_USD", "model_calls_day_usd", "5000", 1000),
        ("RUN_DISK_LIMIT_GB", "disk_per_run_gb", "500", 100),
        ("MH_LABEL_WATCH_SECONDS", "label_watch_seconds", "7200", 3600),
        ("MH_LABEL_WATCH_SECONDS", "label_watch_seconds", "20", 60),
    ],
)
def test_a_default_from_the_environment_outside_the_range_is_held_to_its_nearest_end_and_logged(
    variable, key, given, held, monkeypatch, caplog
):
    documents: dict[str, dict] = {"advanced": {}}
    _documents(monkeypatch, documents)
    monkeypatch.setenv(variable, given)
    with caplog.at_level(logging.ERROR, logger="meta_harness.settings"):
        assert advanced.value(key) == held
        assert advanced.value(key) == held
    [logged] = [r for r in caplog.records if key in r.getMessage()]
    assert variable in logged.getMessage() and logged.fix_at == f"config:advanced.{key}"
    assert advanced.served({}, {})[key]["default"] == held, "the field shows the held value"
    # A value saved on Advanced is in force, so nothing is held any more.
    documents["advanced"] = {key: TAKEN[key][0] or 300}
    advanced.value(key)
    assert f"advanced.{key}" not in fallback.DEFAULTED


def test_a_default_from_a_file_outside_the_range_is_held_and_logged(monkeypatch, caplog):
    from meta_harness.planner import goal_types
    from meta_harness.run_service import writing

    _documents(monkeypatch, {"advanced": {}})
    shipped = writing.filed()
    monkeypatch.setattr(writing, "filed", lambda: {**shipped, "daily_max_usd": "5000"})
    monkeypatch.setattr(goal_types, "filed_round_limit", lambda: 0)
    with caplog.at_level(logging.ERROR, logger="meta_harness.settings"):
        assert advanced.value("writing_pass_day_usd") == Decimal("1000")
        assert advanced.value("document_review_rounds") == 1
    assert {"advanced.writing_pass_day_usd", "advanced.document_review_rounds"} <= set(fallback.DEFAULTED)


def test_each_reader_takes_its_setting_on_its_next_use(monkeypatch):
    from meta_harness import spend
    from meta_harness.planner import goal_types, narratives, overview, plan_review, review_run, store as goals
    from meta_harness.planner import themes, updates
    from meta_harness.run_service import activities, disk_watch, provenance_headers, sandbox, writing

    _documents(monkeypatch, {"advanced": {key: given for key, (given, _) in TAKEN.items()}, "task_policy": {}})
    assert spend._model_calls_most() == Decimal(250)
    assert narratives._day_most() == Decimal("2.50") and narratives.settings()["enabled"] is False
    assert [p["id"] for p in narratives.personas()] == ["exec"]
    assert overview.settings()["max_usd"] == Decimal("3") and overview.settings()["min_seconds"] == 60
    assert writing._daily_most() == Decimal("12.00")
    assert review_run.spend_limit() == Decimal("6.00") and plan_review.max_rounds() == 4
    assert goal_types.round_limit() == 3 and goals._default_overage() == 25
    assert updates.settings()["min_seconds"] == 30 and themes.alerts_label() == ""
    assert activities.merge_wait_minutes() == 0 and disk_watch.limit_gb() == 20
    assert sandbox.services_for({}) == ("postgres",) and sandbox.services_for({"services": []}) == ()
    assert provenance_headers.wanted("acme/not-listed") is False
    context = provenance_headers.Context(run_id="t-1:run-1", candidate="harness:x/y:z")
    assert provenance_headers.render(context) == "Made in t-1:run-1 by harness:x/y:z."


def test_the_tab_is_served_what_it_needs_for_a_number_shown_as_a_switch_and_a_range_that_takes_0(monkeypatch):
    _documents(monkeypatch, {"advanced": {}})
    served = advanced.served({}, {})
    assert served["merge_wait_minutes"]["switch_on"] == 60
    assert served["label_watch_seconds"]["or_zero"] is True and served["label_watch_seconds"]["least"] == "60"
    assert served["default_overage_percent"]["default"] == 10


def test_a_choice_setting_serves_every_value_a_save_takes():
    served = advanced.served({}, {})
    assert served["locale"]["type"] == "choice" and served["locale"]["default"] == "en-US"
    assert {"en-US", "de-DE"} <= set(served["locale"]["choices"])
    assert served["time_zone"]["default"] == "America/Chicago" and "Europe/Berlin" in served["time_zone"]["choices"]
    assert advanced.check({"time_zone": "Mars/Base"}) == [
        'time_zone must be a value from its list on the Advanced tab, such as "America/Chicago"'
    ]


PRICES = {
    "region": "us-central1",
    "machines": [
        {"machine_type": "e2-highmem-8", "vcpus": 8, "memory_gib": 64, "usd_per_hour": "0.36"},
        {"machine_type": "e2-highmem-16", "vcpus": 16, "memory_gib": 128, "usd_per_hour": "0.72"},
        {"machine_type": "n2-highmem-32", "vcpus": 32, "memory_gib": 256, "usd_per_hour": "2.10"},
    ],
}
PRICED = {"machine_prices": PRICES, "profiles": {"profiles": {"lean": {"resources": {"memory_gb": 6}}}}}


def test_auto_scaling_turns_on_with_no_size_set_and_a_smallest_size_holds_no_more_than_the_largest():
    def refused(**document: object) -> list[str]:
        return advanced.check(document, PRICED)

    assert refused(autoscale=True) == []
    assert refused(autoscale=True, autoscale_floor="e2-highmem-8") == []
    assert refused(autoscale=True, autoscale_ceiling="n2-highmem-32") == []
    sizes = {"autoscale_ceiling": "e2-highmem-16", "autoscale_floor": "n2-highmem-32"}
    for on in (True, False):
        assert refused(autoscale=on, **sizes) == ["Fewest task sandboxes at once must be no more than the most."]
    # The same size as both keeps the VM at it.
    assert refused(autoscale=True, autoscale_ceiling="n2-highmem-32", autoscale_floor="n2-highmem-32") == []


def test_the_sizes_are_picked_from_machine_prices_and_one_it_no_longer_lists_never_stops_turning_it_off():
    served = advanced.served({}, PRICED)
    for key in ("autoscale_ceiling", "autoscale_floor"):
        assert served[key]["choices"] == ["e2-highmem-8", "e2-highmem-16", "n2-highmem-32"]
        assert served[key]["default"] is None
    assert served["autoscale"]["default"] is False

    gone = {"autoscale_ceiling": "n2-highmem-64", "autoscale_floor": "n2-highmem-48"}
    assert advanced.check({"autoscale": False, **gone}, PRICED) == []
    assert [reason.split(" ")[0] for reason in advanced.check({"autoscale": True, **gone}, PRICED)] == list(gone)
    for key, name in gone.items():
        [reason] = advanced.check({"autoscale": True, key: name}, PRICED)
        assert reason.startswith(f"{key} must be a value from its list on the Advanced tab")


def test_the_two_limits_serve_what_each_size_runs_and_costs_and_the_size_that_stands_for_an_empty_one():
    small = {"machine_type": "e2-highmem-8", "slots": 4, "usd_per_month": 262.66}
    middle = {"machine_type": "e2-highmem-16", "slots": 12, "usd_per_month": 525.31}
    large = {"machine_type": "n2-highmem-32", "slots": 28, "usd_per_month": 1532.16}
    served = advanced.served({}, PRICED)
    ceiling, floor = served["autoscale_ceiling"], served["autoscale_floor"]
    assert ceiling["servers"] == floor["servers"] == [small, middle, large]
    assert (ceiling["automatic"], floor["automatic"]) == (large, small)
    # Only these two pick a size of server.
    assert [key for key, entry in served.items() if "servers" in entry] == ["autoscale_ceiling", "autoscale_floor"]
    # A saved limit leaves its own empty field as it was, and a size it rules out never stands for the other.
    saved = advanced.served({"autoscale_ceiling": "e2-highmem-16"}, PRICED)
    assert (saved["autoscale_ceiling"]["automatic"], saved["autoscale_floor"]["automatic"]) == (large, small)
    dear = {**PRICES, "machines": [{**m, "usd_per_hour": "9"} for m in PRICES["machines"][:2]] + PRICES["machines"][2:]}
    kept = advanced.served({"autoscale_ceiling": "e2-highmem-16"}, {**PRICED, "machine_prices": dear})
    assert kept["autoscale_floor"]["automatic"]["machine_type"] == "e2-highmem-16"
    none = advanced.served({}, {**PRICED, "machine_prices": {"machines": []}})["autoscale_floor"]
    assert (none["servers"], none["automatic"]) == ([], None)


def test_the_spare_room_is_15_percent_until_a_sysadmin_changes_it(monkeypatch):
    _documents(monkeypatch, {"advanced": {}})
    assert advanced.value("autoscale_spare_percent") == 15
    served = advanced.served({}, {})["autoscale_spare_percent"]
    assert (served["type"], served["default"], served["least"], served["most"]) == ("percent", 15, "0", "100")
    assert advanced.check({"autoscale_spare_percent": 101}) == ["autoscale_spare_percent is 101%, above 100%. Lower it"]


def test_a_saved_size_machine_prices_no_longer_lists_is_read_as_it_was_saved(monkeypatch):
    """The size rule must know which size it was, to stop at the VM's size and say which to pick again."""
    _documents(monkeypatch, {"advanced": {"autoscale_ceiling": "n2-highmem-64"}, "machine_prices": PRICES})
    assert advanced.value("autoscale_ceiling") == "n2-highmem-64" and fallback.DEFAULTED == {}
    # A switch that is neither true nor false reads as off.
    _documents(monkeypatch, {"advanced": {"autoscale": "yes"}, "machine_prices": PRICES})
    assert advanced.value("autoscale") is False and "advanced.autoscale" in fallback.DEFAULTED
