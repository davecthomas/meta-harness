"""The run folder days: the sweep reads them from the Advanced settings, whose save and readers apply one rule, so
the sweep never falls back from a value a save took. The task policy keeps its old keys with their own check until a
later change removes them.
"""

import math

import pytest

from meta_harness import fallback
from meta_harness.config import advanced, kinds, store
from meta_harness.run_service import run_folders

POLICY = {"max_parallel": 4, "review": {"reviewers": ["harness:pi-review/x:y"], "max_rounds": 3}}
KEYS = ("closed_run_days", "failed_run_days", "egress_check_run_days")
REFUSED = (0, -1, "2", True, math.inf, -math.inf, math.nan)
TAKEN = (2, 0.5)


def test_the_run_folder_days_are_these_keys():
    assert set(kinds.DEFAULT_RUN_DAYS) == set(KEYS)


@pytest.mark.parametrize("key", KEYS)
def test_the_task_policys_old_key_keeps_only_its_type(key: str):
    for bad in ("2", True, [2]):
        assert kinds.check_task_policy({**POLICY, key: bad}, fits_vm=False) == [
            f"{key} must be a number of days: how long an ended run folder is kept"
        ], bad
    for taken in (*TAKEN, 0, -1):
        assert kinds.check_task_policy({**POLICY, key: taken}, fits_vm=False) == [], taken


@pytest.mark.parametrize("key", KEYS)
def test_the_advanced_save_refuses_days_that_are_not_a_number_above_0_or_past_90(key: str):
    for bad in (*REFUSED, 91):
        assert advanced.check({key: bad}), bad
    for good in (*TAKEN, 90):
        assert advanced.check({key: good}) == [], good


@pytest.mark.parametrize("key", KEYS)
def test_the_sweep_falls_back_from_exactly_the_days_the_advanced_save_refuses(
    key: str, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", None)
    for value in (*REFUSED, *TAKEN, 90, 91):
        refused = bool(advanced.check({key: value}))
        fallback.DEFAULTED.clear()
        monkeypatch.setattr(
            store, "current_document", lambda kind, value=value: {key: value} if kind == "advanced" else {}
        )

        found = run_folders.days()

        assert (f"advanced.{key}" in fallback.DEFAULTED) is refused, value
        assert found[key] == (float(kinds.DEFAULT_RUN_DAYS[key]) if refused else float(value)), value
