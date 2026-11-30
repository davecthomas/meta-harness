"""Only the person signed in to the console who can see a task approves its workflow change, and only the change
they were shown (tasks/workflow_changes.py)."""

import pytest

from meta_harness import db
from meta_harness.tasks import workflow_changes

from .test_task_owners import _for, _made, _user, nobody_asking  # noqa: F401
from .test_task_service import CALLER_KEY, SERVICE_KEY, _as, api, events, migrated  # noqa: F401

pytestmark = pytest.mark.db
D1, D2 = "1" * 64, "2" * 64


def _keep(task_id: str, digest: str, diff: str = "+on: push") -> None:
    with db.connect(autocommit=True) as conn:
        workflow_changes.keep(conn, task_id, digest, "r-1", [".github/workflows/ci.yml"], diff)


def _approved(task_id: str, digest: str) -> bool:
    with db.connect(autocommit=True) as conn:
        return workflow_changes.approved(conn, task_id, digest)


def _waits(api, owner: str) -> dict:  # noqa: F811
    """The owner's task, waiting for its change D1 to be approved."""
    task = _made(api, owner)
    url = f"/v1/tasks/{task['id']}/status"
    api.post(url, json={"status": "running"}, headers=_as(SERVICE_KEY))
    _keep(task["id"], D1)
    held = {"status": "running", "reason": "it changed ci.yml", "waiting_on": "workflow_change"}
    assert api.post(url, json=held, headers=_as(SERVICE_KEY)).status_code == 200
    return task


def test_its_owner_reads_the_change_and_approves_it_and_nobody_else_can(api, events):  # noqa: F811
    ana, bo = _user("ana"), _user("bo")
    task = _waits(api, ana)
    url = f"/v1/tasks/{task['id']}/workflow-change"

    def approve(headers: dict) -> int:
        return api.post(f"{url}/approve", json={"digest": D1}, headers=headers).status_code

    shown = api.get(url, headers=_for(ana)).json()
    assert shown == {"digest": D1, "files": [".github/workflows/ci.yml"], "diff": "+on: push"}
    assert api.get(url, headers=_for(bo)).status_code == 404

    assert approve(_for(bo)) == 404, "another user, for whom there is no such task"
    assert approve(_as(SERVICE_KEY)) == 403, "a service's own work"
    assert approve(_as(CALLER_KEY)) == 403, "an API key"
    assert not _approved(task["id"], D1)

    assert approve(_for(ana)) == 202
    assert _approved(task["id"], D1) and not _approved(task["id"], D2) and not _approved("t-other", D1)
    assert api.get(url, headers=_for(ana)).status_code == 404, "nothing waits now"
    pending = api.get("/v1/messages/pending", headers=_as(SERVICE_KEY)).json()["messages"]
    assert [(m["deliver"], m["body"]) for m in pending if m["task_id"] == task["id"]] == [("workflow", D1)]
    emitted = [e[0] for e in events.events]
    assert "workflow_change_held" in emitted and "workflow_change_approved" in emitted


def test_a_change_made_since_it_was_shown_is_not_what_was_approved(api):  # noqa: F811
    ana = _user("ana")
    task = _waits(api, ana)
    url = f"/v1/tasks/{task['id']}/workflow-change"
    _keep(task["id"], D2, "+on: pull_request_target")

    late = api.post(f"{url}/approve", json={"digest": D1}, headers=_for(ana))

    assert late.status_code == 409 and "read it again" in late.json()["detail"]
    assert not _approved(task["id"], D1) and not _approved(task["id"], D2)
    assert api.get(url, headers=_for(ana)).json()["digest"] == D2


def test_a_task_that_does_not_wait_takes_no_approval(api):  # noqa: F811
    ana = _user("ana")
    task = _made(api, ana)
    _keep(task["id"], D1)
    early = api.post(f"/v1/tasks/{task['id']}/workflow-change/approve", json={"digest": D1}, headers=_for(ana))
    assert early.status_code == 409 and not _approved(task["id"], D1)


def test_characters_that_hide_or_reorder_what_is_shown_are_written_out():
    shown = workflow_changes.plainly("+run: a\u202eb\u200bc\x1b[2K\r\n\t+é ok")
    assert shown == "+run: a\\u{202e}b\\u{200b}c\\u{1b}[2K\\u{d}\n\t+é ok"
