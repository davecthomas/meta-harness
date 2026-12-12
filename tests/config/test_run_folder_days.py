"""The task policy's run folder days: the save and the run folder sweep apply one rule.

A value the save takes is one the sweep uses, so the sweep never falls back from a setting the save accepted.
"""

import math

import pytest

from meta_harness import fallback
from meta_harness.config import kinds
from meta_harness.run_service import run_folders

POLICY = {"max_parallel": 4, "review": {"reviewers": ["harness:pi-review/x:y"], "max_rounds": 3}}
KEYS = ("closed_run_days", "failed_run_days", "egress_check_run_days")
REFUSED = (0, -1, "2", True, math.inf, -math.inf, math.nan)
TAKEN = (2, 0.5)


def test_the_run_folder_days_are_these_keys():
    assert set(kinds.DEFAULT_RUN_DAYS) == set(KEYS)


@pytest.mark.parametrize("key", KEYS)
def test_the_save_refuses_days_that_are_not_a_number_above_0(key: str):
    for bad in REFUSED:
        assert kinds.check_task_policy({**POLICY, key: bad}, fits_vm=False) == [
            f"{key} must be a number of days above 0: how long an ended run folder is kept"
        ], bad
    for good in TAKEN:
        assert kinds.check_task_policy({**POLICY, key: good}, fits_vm=False) == [], good


@pytest.mark.parametrize("key", KEYS)
def test_the_sweep_falls_back_from_exactly_the_days_the_save_refuses(key: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    for value in (*REFUSED, *TAKEN):
        refused = bool(kinds.check_task_policy({**POLICY, key: value}, fits_vm=False))
        fallback.DEFAULTED.clear()

        found = run_folders.days({key: value})

        assert (f"task_policy.{key}" in fallback.DEFAULTED) is refused, value
        assert found[key] == (float(kinds.DEFAULT_RUN_DAYS[key]) if refused else float(value)), value
