# Created by the meta-harness in run t-09b2d0e9d3e0:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Who wrote a task's status reason: a person's cancellation reason is marked as theirs."""

import pytest

from meta_harness import db
from meta_harness.tasks import store

from .test_task_service import SERVICE_KEY, _as, _task, api, events, migrated  # noqa: F401 - fixtures

pytestmark = pytest.mark.db


def test_a_callers_cancel_reason_is_a_persons_and_a_later_change_clears_it(api):  # noqa: F811
    task = api.post("/v1/tasks", json=_task(goal_id="g-author"), headers=_as(SERVICE_KEY)).json()
    done = api.post(f"/v1/tasks/{task['id']}/cancel", json={"reason": "wrong repo"}, headers=_as(SERVICE_KEY))
    assert done.status_code == 200
    assert done.json()["status"] == "canceled"
    assert done.json()["said"]["raw"] == "wrong repo"
    assert done.json()["said"]["raw_by"] == "person"

    with db.connect(autocommit=True) as conn:
        again, _ = store.set_status(conn, task["id"], "canceled", "Muxxy stopped it")
    assert again["reason_author"] is None
    assert again["said"]["raw_by"] == "muxxy"
