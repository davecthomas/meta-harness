"""A pull request goal's task (tasks/kinds.py PULL_REQUEST) has its pull request from the moment it is made, keeps it
through every send-back, and is never started over or reopened: either would close a pull request Muxxy did not open
or start new work from the base. These tests need Postgres."""

import uuid

import pytest
import starts

from meta_harness import db
from meta_harness.tasks import kinds, store

from .test_task_service import CALLER_KEY, SERVICE_KEY, _as, _task, api, events, migrated  # noqa: F401

pytestmark = pytest.mark.db

REPO = "davecthomas/meta-harness"
PR = f"https://github.com/{REPO}/pull/12"


def _adopted(**overrides) -> dict:
    goal = f"g-{uuid.uuid4().hex[:8]}"
    fields = {
        "external_ref": f"pull-request:{goal}",
        "task_type": "feature",
        "acceptance_checks": [],
        "goal_id": goal,
        "kind": kinds.PULL_REQUEST,
        "pr_url": PR,
    }
    return _task(**{**fields, **overrides})


def _park(api, task_id: str, status: str = "review_unresolved") -> None:  # noqa: F811
    api.post(f"/v1/tasks/{task_id}/status", json={"status": "running"}, headers=_as(SERVICE_KEY))
    api.post(f"/v1/tasks/{task_id}/status", json={"status": status, "pr_url": PR}, headers=_as(SERVICE_KEY))


def test_it_is_made_with_its_pull_request_and_no_other_task_is(api):  # noqa: F811
    made = api.post("/v1/tasks", json=_adopted(), headers=_as(SERVICE_KEY))

    assert made.status_code == 201, made.text
    assert (made.json()["kind"], made.json()["pr_url"], made.json()["status"]) == (kinds.PULL_REQUEST, PR, "queued")
    for wrong, said in (
        (_adopted(pr_url=None), "names its pull request"),
        (_task(pr_url=PR, goal_id="g-x"), "names its pull request"),
        (_adopted(pr_url="https://github.com/other/repo/pull/3"), f"is not a pull request of {REPO}"),
    ):
        refused = api.post("/v1/tasks", json=wrong, headers=_as(SERVICE_KEY))
        assert refused.status_code == 422 and said in refused.text, wrong
    by_caller = api.post("/v1/tasks", json=_adopted(), headers=_as(CALLER_KEY))
    assert by_caller.status_code == 422, "only Muxxy makes one"


def test_a_retry_keeps_its_pull_request_and_goes_back_to_its_review(api):  # noqa: F811
    task = api.post("/v1/tasks", json=_adopted(), headers=_as(SERVICE_KEY)).json()
    _park(api, task["id"], "failed")

    with db.connect() as conn:
        retried, _ = starts.requeue(conn, task["id"], "retry", None, "ops")

    assert (retried["resume"], retried["pr_url"]) == ("review", PR)


def test_it_is_never_started_over_by_a_person_or_the_task_manager(api):  # noqa: F811
    task = api.post("/v1/tasks", json=_adopted(), headers=_as(SERVICE_KEY)).json()
    _park(api, task["id"])

    with db.connect() as conn, pytest.raises(store.TaskError, match="never closes it to start over"):
        starts.requeue(conn, task["id"], "restart", None, "ops")
    body = {"action": "restart", "why": "its fixes did not settle the review", "spent_usd": "1.00"}
    by_supervisor = api.post(f"/v1/tasks/{task['id']}/drive", json=body, headers=_as(SERVICE_KEY))

    assert by_supervisor.status_code == 409 and "never closes it to start over" in by_supervisor.text
    still = api.get(f"/v1/tasks/{task['id']}", headers=_as(SERVICE_KEY)).json()
    assert (still["status"], still["pr_url"]) == ("review_unresolved", PR), "nothing changed"


def test_a_closed_one_is_never_reopened_as_new_work(api):  # noqa: F811
    body = _adopted()
    task = api.post("/v1/tasks", json=body, headers=_as(SERVICE_KEY)).json()
    _park(api, task["id"], "closed")

    reopened = api.post(f"/v1/tasks/{task['id']}/reopen", json=body, headers=_as(SERVICE_KEY))

    assert reopened.status_code == 409 and "ends when that pull request merges" in reopened.text, reopened.text


def test_one_that_only_reviews_names_its_pull_request_too_and_is_never_merged(api):  # noqa: F811
    made = api.post("/v1/tasks", json=_adopted(kind=kinds.PULL_REQUEST_REVIEW), headers=_as(SERVICE_KEY))

    assert made.status_code == 201, made.text
    assert (made.json()["kind"], made.json()["pr_url"]) == (kinds.PULL_REQUEST_REVIEW, PR)
    assert kinds.adopted(made.json())
    refused = api.post(
        "/v1/tasks", json=_adopted(kind=kinds.PULL_REQUEST_REVIEW, pr_url=None), headers=_as(SERVICE_KEY)
    )
    assert refused.status_code == 422 and "names its pull request" in refused.text
    _park(api, made.json()["id"])
    with db.connect() as conn, pytest.raises(store.TaskError, match="only reviews the pull request"):
        starts.requeue(conn, made.json()["id"], "merge", None, "ops")
    body = {"action": "merge", "why": "its review passed", "spent_usd": "1.00"}
    by_supervisor = api.post(f"/v1/tasks/{made.json()['id']}/drive", json=body, headers=_as(SERVICE_KEY))
    assert by_supervisor.status_code == 409 and "only reviews the pull request" in by_supervisor.text
    with db.connect() as conn, pytest.raises(store.TaskError, match="never closes it to start over"):
        starts.requeue(conn, made.json()["id"], "restart", None, "ops")
