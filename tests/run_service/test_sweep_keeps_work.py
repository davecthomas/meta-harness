"""The run folder sweep never deletes a folder a task may still use (first principles 3 and 13).

A retry after a failure that was not the work's goes on from the work its last run kept in the task's run folder
(failures.goes_on). A pass reads the ended tasks once and then walks the folders, so a task retried during the walk
was still on its list as failed. The pass reads such a task again under its row lock, the one each send-back takes,
before it moves the folder aside. These tests drive the Task API's send-back against the task store.
"""

from datetime import UTC, datetime

import psycopg
import pytest

from meta_harness import db
from meta_harness.run_service import run_folders
from meta_harness.supervisor import failures

from tasks.conftest import registry  # noqa: F401 - a fixture: the Task API takes repos from the registry
from tasks.test_retry_keeps_work import SYSTEM_DOWN, _failed, _retry
from tasks.test_task_service import api, events, migrated  # noqa: F401 - fixtures

from .test_run_folders import DAY, NOW, make

pytestmark = pytest.mark.db


def _failed_long_ago(api, conn, root):  # noqa: F811 - the fixture
    """A task that failed outside its work eight days ago, and its run folder, untouched since."""
    task_id = _failed(api, SYSTEM_DOWN)
    conn.execute("UPDATE tasks.task SET status_changed_at = now() - interval '8 days' WHERE id = %s", (task_id,))
    return task_id, make(root, task_id, 8)


def _as_listed(task_id: str) -> dict:
    """What the pass read before its walk reached the task's folder: failed, eight days ago."""
    return {task_id: {"status": "failed", "status_changed_at": datetime.fromtimestamp(NOW - 8 * DAY, UTC)}}


def test_a_retry_sent_back_during_the_walk_keeps_its_folder(api, conn, tmp_path):  # noqa: F811
    task_id, folder = _failed_long_ago(api, conn, tmp_path)
    listed = _as_listed(task_id)

    retried = _retry(api, task_id)

    assert (retried["status"], retried["resume"]) == ("queued", failures.GOES_ON)
    assert run_folders.sweep(tmp_path, tasks=lambda: listed, policy=dict) == []
    assert folder.exists(), "the retry goes on from the work in this folder"


def test_a_task_that_failed_again_after_a_retry_keeps_its_folder_for_its_days(api, conn, tmp_path):  # noqa: F811
    task_id, folder = _failed_long_ago(api, conn, tmp_path)
    listed = _as_listed(task_id)
    _retry(api, task_id)
    _failed(api, SYSTEM_DOWN, task_id)

    assert run_folders.sweep(tmp_path, tasks=lambda: listed, policy=dict) == []
    assert folder.exists(), "its next retry goes on from the same work"


def test_a_task_failed_past_its_days_loses_its_folder_and_a_later_retry_starts_from_the_base(api, conn, tmp_path):  # noqa: F811
    task_id, folder = _failed_long_ago(api, conn, tmp_path)
    found = run_folders.ended_tasks()
    assert found[task_id]["status"] == "failed"

    assert run_folders.sweep(tmp_path, tasks=lambda: found, policy=dict) == [task_id]
    assert not folder.exists() and list(tmp_path.iterdir()) == []
    # The retry still says go on: its workflow finds no work kept and starts from the base (_kept_work).
    assert _retry(api, task_id)["resume"] == failures.GOES_ON


def test_a_send_back_under_way_keeps_the_folder(api, conn, tmp_path):  # noqa: F811
    task_id, folder = _failed_long_ago(api, conn, tmp_path)
    listed = _as_listed(task_id)

    with db.session() as sending_back, sending_back.transaction():
        sending_back.execute("SELECT status FROM tasks.task WHERE id = %s FOR UPDATE", (task_id,))
        assert run_folders.sweep(tmp_path, tasks=lambda: listed, policy=dict) == []
    assert folder.exists()
    assert run_folders.sweep(tmp_path, tasks=lambda: listed, policy=dict) == [task_id], "the next pass decides again"


def test_a_send_back_waits_while_the_sweep_moves_the_folder(api, conn, tmp_path, monkeypatch):  # noqa: F811
    task_id, folder = _failed_long_ago(api, conn, tmp_path)
    listed = _as_listed(task_id)
    moved = run_folders.move_aside
    refused: list[str] = []

    def moving(path):
        # What a send-back's first step meets while the folder moves: the row's lock is the sweep's.
        try:
            conn.execute("SELECT status FROM tasks.task WHERE id = %s FOR UPDATE NOWAIT", (task_id,))
        except psycopg.errors.LockNotAvailable:
            refused.append(task_id)
        return moved(path)

    monkeypatch.setattr(run_folders, "move_aside", moving)

    assert run_folders.sweep(tmp_path, tasks=lambda: listed, policy=dict) == [task_id]
    assert refused == [task_id], "the send-back waited for the move"
    assert not folder.exists()
