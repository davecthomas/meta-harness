"""A task's row is built in one place (tasks/service.py `rows`): the list and the task's own read serve the same
row, so a page that reads one task can put its row into every list that holds the task
(docs/technical-design.md, "Console rules", Updates)."""

import pytest

from meta_harness import remote

from .test_task_service import CALLER_KEY, SERVICE_KEY, _as, _ended, _held, _task, api, events, migrated  # noqa: F401

pytestmark = pytest.mark.db


def _listed(api, task_id: str) -> dict:  # noqa: F811
    found = api.get("/v1/tasks", params={"limit": 1000}, headers=_as(SERVICE_KEY)).json()["tasks"]
    [row] = [task for task in found if task["id"] == task_id]
    return row


def _alone(api, task_id: str) -> dict:  # noqa: F811
    return api.get(f"/v1/tasks/{task_id}", headers=_as(SERVICE_KEY)).json()


def _each_status(api) -> dict[str, str]:  # noqa: F811
    """A task in each of the statuses a page lists, by what it is."""
    queued = api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()
    blocked = api.post("/v1/tasks", json=_task(depends_on=[queued["id"]]), headers=_as(CALLER_KEY)).json()
    running = api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()
    api.post(f"/v1/tasks/{running['id']}/status", json={"status": "running"}, headers=_as(SERVICE_KEY))
    canceled = api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()
    api.post(f"/v1/tasks/{canceled['id']}/cancel", json={"reason": "not wanted"}, headers=_as(CALLER_KEY))
    return {
        "queued": queued["id"],
        "blocked": blocked["id"],
        "running": running["id"],
        "held for budget": _held(api)["id"],
        "ready": _ended(api, "ready")["id"],
        "review unresolved": _ended(api, "review_unresolved")["id"],
        "failed": _ended(api, "failed")["id"],
        "canceled": canceled["id"],
    }


def test_the_list_and_the_tasks_own_read_serve_the_same_row_in_every_status(api):  # noqa: F811
    for what, task_id in _each_status(api).items():
        listed, alone = _listed(api, task_id), _alone(api, task_id)
        # `retry` too: the moves a page is served read it (moves.claim_passed), so every row holds it.
        assert set(alone) - set(listed) == set(), f"{what}: the task's own read holds what the list lacks"
        assert set(listed) - set(alone) == set(), f"{what}: the list holds what the task's own read lacks"
        assert alone == listed, what


def test_a_task_read_alone_says_how_long_it_ran_and_whether_it_can_be_cleared(api, events):  # noqa: F811
    """Both were the list's alone: a page that showed a task read by itself lost its run time and its Clear."""
    task = _ended(api, "ready")
    run = {"run_id": "run-1"}
    events.events.append(
        ("run_prompt", run, {"task_id": task["id"], "time_utc": "2026-12-09T10:00:00+00:00", "position": 1})
    )
    events.events.append(
        ("attempt_finished", run, {"task_id": task["id"], "time_utc": "2026-12-09T10:02:00+00:00", "position": 2})
    )
    alone = _alone(api, task["id"])
    assert alone["run_seconds"] == 120.0 and alone["running_since"] is None
    assert alone["clearable"] is True
    assert _listed(api, task["id"])["run_seconds"] == 120.0


def _claimable(api) -> dict:  # noqa: F811
    """A running task with a pull request, whose review a person may take over."""
    task = api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()
    running = {"status": "running", "pr_url": "https://github.com/o/r/pull/9"}
    api.post(f"/v1/tasks/{task['id']}/status", json=running, headers=_as(SERVICE_KEY))
    return task


def test_a_persons_send_answers_with_the_tasks_row_so_a_page_reads_nothing_again(api):  # noqa: F811
    queued = api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()
    claimed = _claimable(api)
    api.post(f"/v1/tasks/{claimed['id']}/review/claim", headers=_as(CALLER_KEY))
    sends = {
        "cancel": (queued, "cancel", {"reason": "not wanted"}),
        "retry": (_ended(api, "failed"), "retry", None),
        "restart": (_ended(api, "review_unresolved"), "restart", None),
        "merge": (_ended(api, "ready"), "merge", None),
        "clear": (_ended(api, "ready"), "clear", None),
        "a raised limit": (_held(api), "budget", {"action": "raise", "max_usd": "15"}),
        "a review claimed": (_claimable(api), "review/claim", None),
        "a review given back": (claimed, "review/release", None),
        "attempts": (api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json(), "attempts", {"count": 2}),
    }
    for what, (task, path, body) in sends.items():
        sent = api.post(f"/v1/tasks/{task['id']}/{path}", json=body, headers=_as(CALLER_KEY))
        assert sent.status_code in (200, 202), f"{what}: {sent.text}"
        alone = _alone(api, task["id"])
        assert sent.json() == alone, what


class NoAnswer:
    """An event service that does not answer a read, and takes what is sent to it."""

    def emit(self, event_type, payload=None, **fields):
        return "e-1"

    def read(self, *args, **filters):
        raise remote.Unreachable("events", "GET /v1/events")


def test_a_task_is_still_shown_and_a_send_still_answers_when_the_event_service_does_not(migrated):  # noqa: F811
    from fastapi.testclient import TestClient

    from meta_harness.tasks.service import create_app

    app = create_app(NoAnswer(), caller_keys={CALLER_KEY: "ops"}, service_keys={SERVICE_KEY: "run-service"})
    with TestClient(app) as client:
        task = client.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()
        alone = client.get(f"/v1/tasks/{task['id']}", headers=_as(SERVICE_KEY))
        assert alone.status_code == 200 and alone.json()["status"] == "queued"
        assert alone.json()["run_seconds"] is None and alone.json()["running_since"] is None
        listed = client.get("/v1/tasks", params={"limit": 1000}, headers=_as(SERVICE_KEY))
        assert listed.status_code == 200 and task["id"] in [row["id"] for row in listed.json()["tasks"]]
        canceled = client.post(f"/v1/tasks/{task['id']}/cancel", json={"reason": "no"}, headers=_as(CALLER_KEY))
        assert canceled.status_code == 200 and canceled.json()["status"] == "canceled"


def test_a_brief_list_holds_each_tasks_own_facts_and_nothing_a_page_adds(api, events):  # noqa: F811
    """A count of every task read them all in full, megabytes with each one's run events, to use seven fields."""
    ready, queued = _ended(api, "ready"), api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()

    def brief(**params) -> dict[str, dict]:
        asked = {"limit": 1000, "brief": True, **params}
        return {t["id"]: t for t in api.get("/v1/tasks", params=asked, headers=_as(SERVICE_KEY)).json()["tasks"]}

    found, full = brief(), _listed(api, ready["id"])
    facts = {"id", "goal_id", "repo", "title", "status", "pr_url", "created_at"}
    assert {ready["id"], queued["id"]} <= found.keys() and set(found[ready["id"]]) == facts | {"ended"}
    assert found[ready["id"]] == {key: full[key] for key in found[ready["id"]]}, "the same facts as the full row"
    assert queued["id"] not in brief(pr=True) and queued["id"] in brief(pr=False)
    # Sorted by run time the list is read another way. In full, that way would show spend no reader's rule was applied to.
    assert set(brief(sort="running_time")[ready["id"]]) == facts | {"ended"}
