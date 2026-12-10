# Created by the meta-harness in run t-e7c8cdd8b629:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Ended tasks' run folders are deleted after their time, and a low data disk is reported."""

import logging
import os
import time
from collections import namedtuple

import pytest

from meta_harness import fallback
from meta_harness.run_service import run_folders

DAY = 86400
NOW = time.time()
Usage = namedtuple("Usage", "total used free")


def make(root, name, age_days):
    folder = root / name
    (folder / "run-1").mkdir(parents=True)
    file = folder / "run-1" / "log"
    file.write_text("x")
    when = NOW - age_days * DAY
    for path in (file, folder / "run-1", folder):
        os.utime(path, (when, when))
    return folder


def test_ended_folder_past_its_time_goes_and_one_inside_it_stays(tmp_path):
    old, new = make(tmp_path, "t-old", 3), make(tmp_path, "t-new", 1)
    statuses = {"t-old": "closed", "t-new": "canceled"}
    assert run_folders.delete_old(tmp_path, statuses, {}, NOW) == ["t-old"]
    assert not old.exists() and new.exists()


def test_a_change_inside_a_folder_keeps_it(tmp_path):
    folder = make(tmp_path, "t-a", 5)
    os.utime(folder / "run-1" / "log", (NOW, NOW))
    assert run_folders.delete_old(tmp_path, {"t-a": "closed"}, {}, NOW) == []
    assert folder.exists()


@pytest.mark.parametrize("status", ["queued", "blocked", "running", "taken_over", "ready", "review_unresolved"])
def test_open_tasks_keep_their_folders_whatever_their_age(tmp_path, status):
    folder = make(tmp_path, "t-open", 400)
    # An open task is not in the ended list, and a stale list that names it open still keeps it.
    assert run_folders.delete_old(tmp_path, {}, {}, NOW) == []
    assert run_folders.delete_old(tmp_path, {"t-open": status}, {}, NOW) == []
    assert folder.exists()


def test_a_failed_folder_is_kept_for_seven_days(tmp_path):
    six = make(tmp_path, "t-six", 6)
    make(tmp_path, "t-eight", 8)
    statuses = {"t-six": "failed", "t-eight": "failed"}
    assert run_folders.delete_old(tmp_path, statuses, {}, NOW) == ["t-eight"]
    assert six.exists()


def test_egress_check_folders_go_after_two_days(tmp_path):
    old, new = make(tmp_path, "egress-check-aaa", 3), make(tmp_path, "egress-check-bbb", 1)
    assert run_folders.delete_old(tmp_path, {}, {}, NOW) == ["egress-check-aaa"]
    assert new.exists() and not old.exists()


def test_the_policy_sets_the_times(tmp_path):
    folder = make(tmp_path, "t-a", 3)
    assert run_folders.delete_old(tmp_path, {"t-a": "closed"}, {"closed_run_days": 5}, NOW) == []
    assert folder.exists()


def test_a_bad_setting_falls_back_and_is_reported(caplog):
    fallback.DEFAULTED.clear()
    with caplog.at_level(logging.ERROR):
        found = run_folders.days({"closed_run_days": "soon", "failed_run_days": -1, "egress_check_run_days": 4})
    assert found == {"closed_run_days": 2.0, "failed_run_days": 7.0, "egress_check_run_days": 4.0}
    assert set(fallback.DEFAULTED) == {"task_policy.closed_run_days", "task_policy.failed_run_days"}
    assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 2
    fallback.DEFAULTED.clear()


def test_a_low_disk_records_one_problem_and_none_once_space_is_back(tmp_path, caplog):
    make(tmp_path, "t-big", 0)
    with caplog.at_level(logging.ERROR):
        assert run_folders.check_disk(tmp_path, lambda _: Usage(100, 90, 10))
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "t-big" in errors[0].getMessage() and "free" in errors[0].getMessage()
    assert errors[0].problem == "setup" and errors[0].fix_at == run_folders.DISKS_PAGE
    caplog.clear()
    with caplog.at_level(logging.ERROR):
        assert not run_folders.check_disk(tmp_path, lambda _: Usage(100, 50, 50))
    assert not caplog.records
