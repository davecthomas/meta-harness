# Created by the meta-harness in run t-c74b0c748e22:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""A task's `waits_on` lists the issues it still waits for: null until the planner's sweep sets it."""

import pytest

from .test_task_service import CALLER_KEY, SERVICE_KEY, _as, _task, api, events, migrated  # noqa: F401

pytestmark = pytest.mark.db


def test_a_task_row_with_no_waits_on_reads_back_as_null(api):  # noqa: F811
    task = api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()
    assert api.get(f"/v1/tasks/{task['id']}", headers=_as(SERVICE_KEY)).json()["waits_on"] is None


def test_the_sweep_sets_waits_on_and_the_row_keeps_depends_on(api):  # noqa: F811
    first = api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()
    blocked = api.post("/v1/tasks", json=_task(depends_on=[first["id"], "x"]), headers=_as(CALLER_KEY)).json()
    unset = api.get(f"/v1/tasks/{first['id']}", headers=_as(SERVICE_KEY)).json()
    assert unset["waits_on"] is None, "null until the sweep sets it"
    done = api.post(f"/v1/tasks/{blocked['id']}/waits_on", json={"refs": ["x"]}, headers=_as(SERVICE_KEY))
    assert done.status_code == 200, done.text
    row = api.get(f"/v1/tasks/{blocked['id']}", headers=_as(SERVICE_KEY)).json()
    assert row["waits_on"] == ["x"] and row["depends_on"] == [first["id"], "x"] and row["status"] == "blocked"


def test_a_caller_cannot_set_waits_on(api):  # noqa: F811
    task = api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()
    refused = api.post(f"/v1/tasks/{task['id']}/waits_on", json={"refs": []}, headers=_as(CALLER_KEY))
    assert refused.status_code in (401, 403)


@pytest.mark.parametrize("stop", ["failed", "review_unresolved"])
def test_a_stop_starts_with_no_wait_and_keeps_that_what_it_waited_for_closed(api, stop):  # noqa: F811
    task = api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()

    def post(route: str, body: dict) -> dict:
        done = api.post(f"/v1/tasks/{task['id']}/{route}", json=body, headers=_as(SERVICE_KEY))
        assert done.status_code == 200, done.text
        return done.json()

    post("waits_on", {"refs": ["x"]})
    assert post("status", {"status": "running"})["waits_on"] == ["x"]
    assert post("status", {"status": stop, "reason": "it needs another change"})["waits_on"] is None
    assert post("waits_on", {"refs": []})["waits_on"] == []
    assert post("status", {"status": stop, "reason": "said again"})["waits_on"] == [], "it is the same stop"
    assert post("waits_on", {"refs": None})["waits_on"] is None
