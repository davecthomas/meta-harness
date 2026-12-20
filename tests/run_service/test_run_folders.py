# Created by the meta-harness in run t-e7c8cdd8b629:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Ended tasks' run folders are deleted after their time, a folder a task may still use stays, and a low data disk
is reported. The task store's side, its row lock against a send-back, is in test_sweep_keeps_work.py."""

import logging
import os
import time
from collections import namedtuple
from datetime import UTC, datetime

import pytest

from meta_harness import fallback
from meta_harness.config import kinds, store as config_store
from meta_harness.run_service import run_folders

DAY = 86400
NOW = time.time()
Usage = namedtuple("Usage", "total used free")
OPEN = ["queued", "blocked", "running", "taken_over", "ready", "review_unresolved"]


def make(root, name, age_days):
    folder = root / name
    (folder / "run-1").mkdir(parents=True)
    file = folder / "run-1" / "log"
    file.write_text("x")
    when = NOW - age_days * DAY
    for path in (file, folder / "run-1", folder):
        os.utime(path, (when, when))
    return folder


def task(status, ended_days=30):
    """A task as the store holds it: its status, and when it took that status."""
    return {"status": status, "status_changed_at": datetime.fromtimestamp(NOW - ended_days * DAY, UTC)}


def listed(statuses, ended_days=30):
    return {task_id: task(status, ended_days) for task_id, status in statuses.items()}


def store(rows):
    """A claim that reads each task from rows, as the task store does under its lock, and moves the folder aside."""

    def take(task_id, folder, limits, now):
        if run_folders.in_use(rows.get(task_id), limits, now):
            return None
        return run_folders.move_aside(folder)

    return take


# The days each kind of folder is kept when the Advanced settings leave them out.
DAYS = {key: float(days) for key, days in kinds.DEFAULT_RUN_DAYS.items()}


def delete_old(root, statuses, limits=None, now_in_store=None):
    """One walk over root with the ended tasks listed as statuses, the store answering as now_in_store (the list
    itself when not given). limits: days that differ from the defaults."""
    tasks = listed(statuses)
    return run_folders.delete_old(
        root, tasks, {**DAYS, **(limits or {})}, NOW, store(tasks if now_in_store is None else now_in_store)
    )


def test_ended_folder_past_its_time_goes_and_one_inside_it_stays(tmp_path):
    old, new = make(tmp_path, "t-old", 3), make(tmp_path, "t-new", 1)
    assert delete_old(tmp_path, {"t-old": "closed", "t-new": "canceled"}) == ["t-old"]
    assert not old.exists() and new.exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["t-new"], "nothing is left moved aside"


def test_a_change_inside_a_folder_keeps_it(tmp_path):
    folder = make(tmp_path, "t-a", 5)
    os.utime(folder / "run-1" / "log", (NOW, NOW))
    assert delete_old(tmp_path, {"t-a": "closed"}) == []
    assert folder.exists()


@pytest.mark.parametrize("status", OPEN)
def test_open_tasks_keep_their_folders_whatever_their_age(tmp_path, status):
    folder = make(tmp_path, "t-open", 400)
    # An open task is not in the ended list, and a stale list that names it open still keeps it.
    assert delete_old(tmp_path, {}) == []
    assert delete_old(tmp_path, {"t-open": status}) == []
    assert folder.exists()


def test_a_failed_folder_is_kept_for_seven_days(tmp_path):
    six = make(tmp_path, "t-six", 6)
    make(tmp_path, "t-eight", 8)
    assert delete_old(tmp_path, {"t-six": "failed", "t-eight": "failed"}) == ["t-eight"]
    assert six.exists()


def test_egress_check_folders_go_after_two_days(tmp_path):
    old, new = make(tmp_path, "egress-check-aaa", 3), make(tmp_path, "egress-check-bbb", 1)
    assert delete_old(tmp_path, {}) == ["egress-check-aaa"]
    assert new.exists() and not old.exists()


def test_the_settings_set_the_times(tmp_path):
    folder = make(tmp_path, "t-a", 3)
    assert delete_old(tmp_path, {"t-a": "closed"}, {"closed_run_days": 5}) == []
    assert folder.exists()


@pytest.mark.parametrize(
    ("row", "used"),
    [
        (None, True),
        *((task(status, 400), True) for status in OPEN),
        (task("failed", 6), True),
        (task("failed", 8), False),
        (task("closed", 1), True),
        (task("closed", 3), False),
        (task("canceled", 3), False),
        ({"status": "failed", "status_changed_at": None}, False),
    ],
)
def test_a_task_uses_its_folder_until_it_has_been_ended_for_its_days(row, used):
    # No task (a folder no task owns) and an open task keep it. An ended task keeps it for its days after it ended,
    # however old the folder: a retry of a recent failure goes on from the work in it.
    assert run_folders.in_use(row, DAYS, NOW) is used


@pytest.mark.parametrize("now_in_store", [task("queued", 0), task("running", 0), task("failed", 0)])
def test_a_task_retried_after_the_pass_read_it_keeps_its_folder(tmp_path, now_in_store):
    # The pass read the task as failed eight days ago. Since then it was sent back (queued), its workflow goes on
    # from the work in the folder (running), or that workflow failed again (failed, just now).
    folder = make(tmp_path, "t-a", 8)
    assert delete_old(tmp_path, {"t-a": "failed"}, now_in_store={"t-a": now_in_store}) == []
    assert folder.exists()


def test_a_folder_is_moved_aside_before_it_is_deleted(tmp_path, monkeypatch):
    # A new run of the task makes a new folder under the task's name, and never meets one half deleted.
    make(tmp_path, "t-a", 3)
    deleting = []
    monkeypatch.setattr(run_folders.shutil, "rmtree", lambda path: deleting.append(path.name))
    assert delete_old(tmp_path, {"t-a": "closed"}) == ["t-a"]
    assert len(deleting) == 1 and deleting[0].startswith(f"{run_folders.GONE_PREFIX}t-a-")
    assert not (tmp_path / "t-a").exists()


def test_a_folder_a_pass_moved_aside_and_left_is_deleted_by_the_next(tmp_path):
    left = make(tmp_path, f"{run_folders.GONE_PREFIX}t-a-1", 0)
    assert delete_old(tmp_path, {}) == []
    assert not left.exists()


def test_a_folder_that_cannot_be_moved_stays_and_is_reported(tmp_path, caplog):
    folder = make(tmp_path, "t-a", 3)

    def refused(task_id, folder, limits, now):
        raise PermissionError("read-only file system")

    with caplog.at_level(logging.WARNING):
        assert run_folders.delete_old(tmp_path, listed({"t-a": "closed"}), DAYS, NOW, refused) == []
    assert folder.exists()
    assert "run folder t-a could not be deleted" in caplog.text


def test_the_days_come_from_the_advanced_settings_and_a_bad_one_falls_back(monkeypatch, caplog):
    monkeypatch.setattr(fallback, "DEFAULTED", {})
    monkeypatch.setattr(fallback, "_resend", None)
    documents: dict[str, dict] = {"advanced": {"closed_run_days": 5}}
    monkeypatch.setattr(config_store, "current_document", lambda kind: documents.get(kind, {}))
    assert run_folders.days() == {"closed_run_days": 5.0, "failed_run_days": 7.0, "egress_check_run_days": 2.0}

    documents["advanced"] = {"closed_run_days": "soon", "failed_run_days": 400, "egress_check_run_days": 4}
    with caplog.at_level(logging.ERROR):
        assert run_folders.days() == {"closed_run_days": 2.0, "failed_run_days": 7.0, "egress_check_run_days": 4.0}
    assert set(fallback.DEFAULTED) == {"advanced.closed_run_days", "advanced.failed_run_days"}
    assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 2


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
