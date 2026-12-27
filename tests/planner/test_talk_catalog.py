# Created by Muxxy in run t-d340391b453a:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""The settings of the talk_find job: config/planner.json's `cutoff` and `most`."""

import pytest

from meta_harness import fallback
from meta_harness.config import ai_models
from meta_harness.planner import talk_catalog


def _file(monkeypatch: pytest.MonkeyPatch, section: object) -> None:
    monkeypatch.setattr(ai_models, "planner_file", lambda: {"talk_find": section})
    fallback.DEFAULTED.clear()


def test_the_shipped_file_sets_both():
    assert talk_catalog.settings() == talk_catalog.Settings(cutoff=0.4, most=5)


def test_good_values_are_read(monkeypatch: pytest.MonkeyPatch):
    _file(monkeypatch, {"cutoff": 0, "most": 2})
    assert talk_catalog.settings() == talk_catalog.Settings(cutoff=0.0, most=2)
    assert not fallback.DEFAULTED


@pytest.mark.parametrize("cutoff", [1.5, -0.1, "high", True, float("nan")])
def test_a_bad_cutoff_falls_back_and_is_recorded(monkeypatch: pytest.MonkeyPatch, cutoff: object):
    _file(monkeypatch, {"cutoff": cutoff, "most": 3})
    assert talk_catalog.settings() == talk_catalog.Settings(cutoff=0.4, most=3)
    assert list(fallback.DEFAULTED) == ["talk_find.cutoff"]


@pytest.mark.parametrize("most", [0, -1, 2.5, "5", True])
def test_a_bad_most_falls_back_and_is_recorded(monkeypatch: pytest.MonkeyPatch, most: object):
    _file(monkeypatch, {"cutoff": 0.5, "most": most})
    assert talk_catalog.settings() == talk_catalog.Settings(cutoff=0.5, most=5)
    assert list(fallback.DEFAULTED) == ["talk_find.most"]


def test_a_missing_key_uses_the_defaults(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(ai_models, "planner_file", lambda: {})
    assert talk_catalog.settings() == talk_catalog.Settings(cutoff=0.4, most=5)
