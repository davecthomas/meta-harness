"""A task's reads: the repos its runs read besides their own (docs/technical-design.md, "Picking repos")."""

import pytest

from meta_harness.tasks import store

from .test_task_service import CALLER_KEY, SERVICE_KEY, _as, _task, api, events, migrated  # noqa: F401 - fixtures

pytestmark = pytest.mark.db


def test_a_task_keeps_the_repos_it_reads_and_a_remade_one_takes_the_new_ones(api):  # noqa: F811
    body = _task(goal_id="g-reads", reads=["o/api", "o/docs"])
    made = api.post("/v1/tasks", json=body, headers=_as(SERVICE_KEY))
    task = made.json()
    assert made.status_code == 201 and task["reads"] == ["o/api", "o/docs"]
    assert api.get(f"/v1/tasks/{task['id']}", headers=_as(SERVICE_KEY)).json()["reads"] == ["o/api", "o/docs"]

    api.post(f"/v1/tasks/{task['id']}/cancel", json={"reason": "plan again"}, headers=_as(SERVICE_KEY))
    remade = api.post("/v1/tasks", json={**body, "reads": ["o/api"]}, headers=_as(SERVICE_KEY))
    assert remade.status_code == 200 and remade.json()["id"] == task["id"] and remade.json()["reads"] == ["o/api"]


def test_a_task_that_names_no_reads_reads_none(api):  # noqa: F811
    assert api.post("/v1/tasks", json=_task(), headers=_as(CALLER_KEY)).json()["reads"] == []


def test_a_callers_key_reads_only_a_registered_repo(api):  # noqa: F811
    refused = api.post("/v1/tasks", json=_task(reads=["someone/unregistered"]), headers=_as(CALLER_KEY))
    assert refused.status_code == 422
    assert "someone/unregistered is not in the repo registry" in refused.json()["detail"]


def test_a_task_reads_at_most_the_cap(api):  # noqa: F811
    many = [f"o/r{n}" for n in range(store.MAX_READS + 1)]
    refused = api.post("/v1/tasks", json=_task(goal_id="g-reads", reads=many), headers=_as(SERVICE_KEY))
    assert refused.status_code == 422 and "name fewer" in refused.json()["detail"]


def test_a_read_naming_an_unlisted_local_path_is_refused(api, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("MH_LOCAL_REPO_ROOTS", str(tmp_path / "repos"))
    refused = api.post("/v1/tasks", json=_task(reads=[str(tmp_path / "elsewhere.git")]), headers=_as(SERVICE_KEY))
    assert refused.status_code == 422 and "MH_LOCAL_REPO_ROOTS" in refused.json()["detail"]


def test_a_read_must_be_a_repo_and_two_reads_never_share_a_folder(api):  # noqa: F811
    for bad in ("../..", "o/..", "", "o/api/sub"):
        refused = api.post("/v1/tasks", json=_task(goal_id="g-reads", reads=[bad]), headers=_as(SERVICE_KEY))
        assert refused.status_code == 422 and "is not a repo to read" in refused.json()["detail"], bad
    clash = api.post("/v1/tasks", json=_task(goal_id="g-reads", reads=["o/API", "O/api"]), headers=_as(SERVICE_KEY))
    assert clash.status_code == 422 and "would be read in the same folder" in clash.json()["detail"]
