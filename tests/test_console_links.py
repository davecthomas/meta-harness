"""The console's address, as the services read it for the links they write outside the console."""

import pytest

from meta_harness import console_links, fallback


@pytest.fixture(autouse=True)
def nothing_fell_back(monkeypatch):
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", None)


def test_a_bad_address_is_listed_at_startup_with_the_release_stack_as_its_fix_and_none_is_quiet(monkeypatch, caplog):
    # Local development and the zero-cost end-to-end check run with none: no link, and nothing to fix.
    monkeypatch.delenv("MH_CONSOLE_ORIGIN", raising=False)
    console_links.check_settings()
    assert fallback.DEFAULTED == {} and not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]
    assert console_links.page("task", "t-1") == ""

    monkeypatch.setenv("MH_CONSOLE_ORIGIN", "muxxy.example.app")
    console_links.check_settings()
    entry = fallback.DEFAULTED["MH_CONSOLE_ORIGIN"]
    assert entry["value"] == "muxxy.example.app" and entry["fix"] == console_links.FIX
    assert "remove it" not in entry["fix"], "the deploy writes the value, so removing it fixes nothing"
    assert console_links.page("task", "t-1") == ""

    monkeypatch.setenv("MH_CONSOLE_ORIGIN", "https://muxxy.example.app/, https://old.example.app")
    console_links.check_settings()
    assert fallback.DEFAULTED == {}, "a good address leaves what needs the operator"
    assert console_links.page("task", "t-1") == "https://muxxy.example.app/tasks/t-1"
    assert console_links.page("goal", "g-1") == "https://muxxy.example.app/goals/g-1"


def test_the_planner_checks_the_address_when_it_starts():
    from pathlib import Path

    service = (Path(__file__).resolve().parents[1] / "src" / "meta_harness" / "planner" / "service.py").read_text()
    assert "    console_links.check_settings()\n" in service
