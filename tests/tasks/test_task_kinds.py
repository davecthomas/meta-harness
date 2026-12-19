"""What a task is for beside its type, its kind, set once when it is made (tasks/kinds.py), and the seed of a
document's fix: kept on the task's row and served with it. Only Muxxy's services set them; the task client names a
kind with every task it submits, so only a task an older client made has none. These tests need Postgres."""

import pytest

from meta_harness.tasks import kinds
from meta_harness.tasks.client import TaskClient

from .test_task_service import CALLER_KEY, SERVICE_KEY, _as, _task, api, events, migrated  # noqa: F401

pytestmark = pytest.mark.db

DOC = "docs/exports.md"


def test_a_tasks_kind_and_seed_are_kept_on_its_row_and_served_with_it(api):  # noqa: F811
    body = _task(task_type="docs", kind=kinds.DOCUMENT_FIX, seed="# Exports\n", paths=[DOC], goal_id="g-1")

    made = api.post("/v1/tasks", json=body, headers=_as(SERVICE_KEY))

    assert made.status_code == 201, made.text
    assert (made.json()["kind"], made.json()["seed"]) == (kinds.DOCUMENT_FIX, "# Exports\n")
    read = api.get(f"/v1/tasks/{made.json()['id']}", headers=_as(SERVICE_KEY)).json()
    assert (read["kind"], read["seed"]) == (kinds.DOCUMENT_FIX, "# Exports\n")
    review = api.post("/v1/tasks", json=_task(task_type="plan", kind=kinds.DOCUMENT_REVIEW), headers=_as(SERVICE_KEY))
    assert (review.json()["kind"], review.json()["seed"]) == (kinds.DOCUMENT_REVIEW, None)


def test_an_ordinary_task_is_of_kind_empty_and_one_an_older_client_made_has_none(api):  # noqa: F811
    ordinary = api.post("/v1/tasks", json=_task(kind=""), headers=_as(CALLER_KEY))
    older = api.post("/v1/tasks", json=_task(), headers=_as(SERVICE_KEY))

    assert ordinary.status_code == 201 and ordinary.json()["kind"] == ""
    assert older.status_code == 201 and older.json()["kind"] is None, "each reader knows it by the test it used before"


def test_only_muxxy_sets_a_kind_or_a_seed_and_only_a_fix_of_one_file_has_a_seed(api):  # noqa: F811
    by_caller = api.post("/v1/tasks", json=_task(kind=kinds.DOCUMENT_REVIEW), headers=_as(CALLER_KEY))
    assert by_caller.status_code == 422 and "only Muxxy creates a task with a kind or a seed" in by_caller.text
    unknown = api.post("/v1/tasks", json=_task(kind="something"), headers=_as(SERVICE_KEY))
    assert unknown.status_code == 422 and "kind 'something' is not one of" in unknown.text
    for wrong in (
        _task(kind=kinds.DOCUMENT_REVIEW, seed="x", paths=[DOC]),
        _task(kind=kinds.DOCUMENT_FIX, seed="x", paths=[DOC, "README.md"]),
        _task(kind="", seed="x"),
    ):
        refused = api.post("/v1/tasks", json=wrong, headers=_as(SERVICE_KEY))
        assert refused.status_code == 422 and "with one path has a seed" in refused.text, wrong


def test_the_task_client_names_a_kind_with_every_task_it_submits(monkeypatch):
    sent: list[dict] = []
    client = TaskClient("http://tasks.test", "key")
    monkeypatch.setattr(client, "_call", lambda method, path, actor=None, **kw: sent.append(kw["json"]) or {})

    client.create(external_ref="r-1", repo="o/r", title="t")
    client.create(external_ref="r-2", repo="o/r", title="t", kind=kinds.PLAN_REVIEW)

    assert [body["kind"] for body in sent] == ["", kinds.PLAN_REVIEW]
