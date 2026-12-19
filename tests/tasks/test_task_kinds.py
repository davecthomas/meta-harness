"""What a task is for beside its type, its kind, set once when it is made (tasks/kinds.py) and served on the task's
row, and the seed of a document's fix, read apart from the row. Only Muxxy's services set them; the task client names
a kind with every task it submits, so only a task an older client made has none. These tests need Postgres."""

import uuid

import goal_rows
import pytest

from meta_harness import db, said
from meta_harness.tasks import kinds
from meta_harness.tasks.client import TaskClient

from .test_task_service import CALLER_KEY, SERVICE_KEY, _as, _task, api, events, migrated  # noqa: F401

pytestmark = pytest.mark.db

DOC = "docs/exports.md"


def test_a_tasks_kind_is_served_on_its_row_and_its_seed_only_by_a_read_of_its_own(api):  # noqa: F811
    body = _task(task_type="docs", kind=kinds.DOCUMENT_FIX, seed="# Exports\n", paths=[DOC], goal_id="g-1")

    made = api.post("/v1/tasks", json=body, headers=_as(SERVICE_KEY))

    assert made.status_code == 201, made.text
    assert made.json()["kind"] == kinds.DOCUMENT_FIX and "seed" not in made.json()
    task_id = made.json()["id"]
    read = api.get(f"/v1/tasks/{task_id}", headers=_as(SERVICE_KEY)).json()
    assert read["kind"] == kinds.DOCUMENT_FIX and "seed" not in read
    assert api.get(f"/v1/tasks/{task_id}/seed", headers=_as(SERVICE_KEY)).json() == {"seed": "# Exports\n"}
    review = api.post("/v1/tasks", json=_task(task_type="plan", kind=kinds.DOCUMENT_REVIEW), headers=_as(SERVICE_KEY))
    assert review.json()["kind"] == kinds.DOCUMENT_REVIEW
    assert api.get(f"/v1/tasks/{review.json()['id']}/seed", headers=_as(SERVICE_KEY)).json() == {"seed": None}
    assert api.get("/v1/tasks/t-none/seed", headers=_as(SERVICE_KEY)).status_code == 404


def test_no_list_of_tasks_carries_a_fix_tasks_seed(api):  # noqa: F811
    seed = "x" * 200_000  # specs.MAX_CHARS: a whole document
    goal = f"g-{uuid.uuid4().hex[:8]}"
    body = _task(task_type="docs", kind=kinds.DOCUMENT_FIX, seed=seed, paths=[DOC], goal_id=goal)
    made = api.post("/v1/tasks", json=body, headers=_as(SERVICE_KEY))
    assert made.status_code == 201, made.text

    listed = api.get("/v1/tasks", headers=_as(SERVICE_KEY))
    by_goal = api.get("/v1/tasks", params={"goal_id": goal, "status": "queued"}, headers=_as(SERVICE_KEY))

    assert listed.json()["tasks"] and all("seed" not in row for row in listed.json()["tasks"])
    assert [row["id"] for row in by_goal.json()["tasks"]] == [made.json()["id"]]
    assert len(by_goal.content) < 50_000, f"a list of one task is {len(by_goal.content):,} bytes"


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


def test_a_persons_retry_of_a_fix_task_muxxy_no_longer_runs_answers_with_improve_again(api):  # noqa: F811
    """A goal runs every task of its document's fixes while it reviews it (scheduler/admission.py), so Retry runs only
    the task of its newest fix, under way or ended without landing: one of a fix that was left, or of an older fix,
    answers with what to do instead (tasks/service.py `_fix_left`)."""
    person = {**_as(SERVICE_KEY), "X-MH-Actor": "op@example.com", "X-MH-Role": "user"}
    with db.connect(autocommit=True) as conn:
        goal = goal_rows.insert(conn, "op@example.com", status="reviewing", repos=["davecthomas/meta-harness"])
    made = {}
    for name in ("left", "ended", "ordinary"):
        kind = "" if name == "ordinary" else kinds.DOCUMENT_FIX
        body = _task(task_type="docs", kind=kind, paths=[DOC], goal_id=goal)
        made[name] = api.post("/v1/tasks", json=body, headers=_as(SERVICE_KEY)).json()["id"]
    try:
        with db.connect(autocommit=True) as conn:
            conn.execute("UPDATE tasks.task SET status = 'canceled' WHERE id = ANY(%s)", (list(made.values()),))
            for round_no, name, state in ((1, "left", "left"), (2, "ended", "ended")):
                conn.execute(
                    "INSERT INTO planner.document_fix (goal_id, round, version, ref, task_id, repo, path, state) "
                    "VALUES (%s, %s, 'v1', %s, %s, 'davecthomas/meta-harness', %s, %s)",
                    (goal, round_no, f"github:o/r#{round_no}", made[name], DOC, state),
                )

        for action in ("retry", "restart"):
            refused = api.post(f"/v1/tasks/{made['left']}/{action}", headers=person)
            assert refused.status_code == 409 and refused.json()["detail"] == said.FIX_TASK_LEFT, refused.text
        assert api.post(f"/v1/tasks/{made['ended']}/retry", headers=person).status_code == 202
        assert api.post(f"/v1/tasks/{made['ordinary']}/retry", headers=person).status_code == 202
    finally:
        with db.connect(autocommit=True) as conn:
            conn.execute("DELETE FROM planner.document_fix WHERE goal_id = %s", (goal,))
