# Created by the meta-harness in run t-69afc756a986:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Start after: a goal saved to wait for other goals starts by itself once they end, takes the issues they
held, and may be started at once. The API runs against Postgres with fakes for the tracker and the Task API."""

import uuid

import pytest

from meta_harness import db
from meta_harness.planner import store

from .test_planner import OPERATOR, migrated, registry  # noqa: F401 - fixtures
from .test_planning import REPO, _labeled, planned, untracked  # noqa: F401, F811 - the fixtures these tests run on

pytestmark = pytest.mark.db


def _number() -> int:
    """An issue number no other run used: links outlive a test in the shared database."""
    return 5_000_000 + uuid.uuid4().int % 10**12


def _post(client, **fields):
    return client.post("/v1/goals", json={"statement": "Fix the console", "repos": [REPO], **fields}, headers=OPERATOR)


def _held(client, github, title: str = "Crash on save") -> tuple[dict, str]:
    """A goal that holds one picked issue, and the issue's ref."""
    ref = github.add(REPO, _number(), body="Do it.\n\n## Acceptance checks\n- make test", title=title)
    made = _post(client, refs=[ref])
    assert made.status_code == 201, made.text
    return made.json(), ref


def _plans(tasks, goal: dict) -> list[dict]:
    return [t for t in tasks.tasks.values() if t.get("task_type") == "plan" and t.get("goal_id") == goal["id"]]


def _read(client, goal: dict) -> dict:
    return client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()


def _release(client) -> None:
    client.portal.call(client.app.state.release_waiting)


def _holder(ref: str) -> str | None:
    with db.session(autocommit=True) as conn:
        return store.holders(conn, [ref]).get(ref)


def test_a_goal_saved_with_start_after_waits_then_starts_and_plans_when_the_goal_it_waits_for_is_met(planned):  # noqa: F811
    client, _, github, tasks, _ = planned
    first, _ = _labeled(client, github, ["Crash on save"])
    second, _ = _labeled(client, github, ["Slow export"], start_after=[first["id"]])

    assert second["status"] == "paused" and second["start_after"] == [first["id"]]
    read = _read(client, second)
    assert read["start_after"] == [first["id"]]
    assert [(w["id"], w["status"]) for w in read["waits_for"]] == [(first["id"], "planning")]
    assert not _plans(tasks, second)
    _release(client)
    assert _read(client, second)["status"] == "paused" and not _plans(tasks, second)

    client.post(f"/v1/goals/{first['id']}/cancel", headers=OPERATOR)
    _release(client)

    started = _read(client, second)
    assert started["status"] == "planning" and started["start_after"] == []
    assert _plans(tasks, second)


def test_an_issue_the_awaited_goal_holds_is_claimed_when_it_ends_and_the_goal_plans_over_it(planned):  # noqa: F811
    client, _, github, tasks, _ = planned
    first, ref = _held(client, github)

    second = _post(client, refs=[ref], start_after=[first["id"]]).json()

    assert second["status"] == "paused"
    assert f"{ref} is held by goal {first['id']}; this goal takes it when that goal ends." in second["said"]
    assert _read(client, second)["start_after_pending"] == [ref]
    assert _holder(ref) == first["id"]
    client.post(f"/v1/goals/{first['id']}/cancel", headers=OPERATOR)
    _release(client)

    started = _read(client, second)
    assert started["status"] == "planning" and started["start_after_refs"] == []
    assert [link["ref"] for link in started["issues"]] == [ref]
    assert _holder(ref) == second["id"] and _plans(tasks, second)


def test_an_issue_an_open_goal_it_does_not_wait_for_holds_is_left_out(planned):  # noqa: F811
    client, _, github, _, _ = planned
    awaited, _ = _held(client, github)
    other, ref = _held(client, github, "Slow export")
    extra = github.add(REPO, _number(), body="Do it.\n\n## Acceptance checks\n- make test", title="Third")

    second = _post(client, refs=[ref, extra], start_after=[awaited["id"]]).json()

    assert any(ref in line and "left out" in line and other["id"] in line for line in second["said"])
    assert _read(client, second)["start_after_pending"] == []
    assert _holder(ref) == other["id"]


def test_a_goal_waiting_for_two_starts_after_the_last_one_ends(planned):  # noqa: F811
    client, _, github, tasks, _ = planned
    one, _ = _labeled(client, github, ["One"])
    two, _ = _labeled(client, github, ["Two"])
    third, _ = _labeled(client, github, ["Three"], start_after=[one["id"], two["id"]])

    client.post(f"/v1/goals/{one['id']}/cancel", headers=OPERATOR)
    _release(client)
    assert _read(client, third)["status"] == "paused" and not _plans(tasks, third)
    client.post(f"/v1/goals/{two['id']}/cancel", headers=OPERATOR)
    _release(client)
    assert _read(client, third)["status"] == "planning" and _plans(tasks, third)


def test_start_starts_a_waiting_goal_at_once_and_claims_the_issues_no_open_goal_holds(planned):  # noqa: F811
    client, _, github, tasks, _ = planned
    kept = github.add(REPO, _number(), body="Do it.\n\n## Acceptance checks\n- make test", title="Kept")
    free = github.add(REPO, _number(), body="Do it.\n\n## Acceptance checks\n- make test", title="Free")
    awaited = _post(client, refs=[kept, free]).json()
    waiting = _post(client, refs=[kept, free], start_after=[awaited["id"]]).json()
    assert set(_read(client, waiting)["start_after_pending"]) == {kept, free}
    with db.session(autocommit=True) as conn:
        store.drop_ref(conn, awaited["id"], free)

    started = client.post(f"/v1/goals/{waiting['id']}/resume", headers=OPERATOR)

    assert started.status_code == 200, started.text
    body = _read(client, waiting)
    assert body["status"] == "planning" and body["start_after"] == [] and body["start_after_refs"] == []
    assert _holder(free) == waiting["id"] and _holder(kept) == awaited["id"]
    assert any(kept in line and awaited["id"] in line for line in started.json()["said"])
    assert _plans(tasks, waiting)


def test_an_awaited_goal_that_stopped_raises_the_need_and_start_now_starts_the_waiting_goal(planned):  # noqa: F811
    client, _, github, tasks, _ = planned
    first, _ = _labeled(client, github, ["Crash on save"])
    second, _ = _labeled(client, github, ["Slow export"], start_after=[first["id"]])

    def starts() -> list[dict]:
        found = client.get("/v1/needs", headers=OPERATOR).json()["needs"]
        return [n for n in found if n["action"] == "resume" and n["goal_id"] == second["id"]]

    assert not starts()

    assert client.post(f"/v1/goals/{first['id']}/pause", headers=OPERATOR).status_code == 200

    [need] = starts()
    assert need["asks"] == "Start now"
    assert need["what"] == f"{second['statement']} waits for {first['statement']}, which is paused."
    assert client.post(f"/v1/goals/{need['goal_id']}/resume", headers=OPERATOR).status_code == 200
    assert _read(client, second)["status"] == "planning" and _plans(tasks, second)


def test_a_start_that_is_refused_keeps_the_wait_and_the_pending_issue(planned):  # noqa: F811
    client, _, github, tasks, _ = planned
    first, ref = _held(client, github)
    second = _post(client, refs=[ref], start_after=[first["id"]]).json()

    refused = client.post(f"/v1/goals/{second['id']}/resume", headers=OPERATOR)

    assert refused.status_code == 409, refused.text
    kept = _read(client, second)
    assert kept["status"] == "paused" and kept["start_after"] == [first["id"]]
    assert kept["start_after_pending"] == [ref]
    assert _holder(ref) == first["id"] and not _plans(tasks, second)
    client.post(f"/v1/goals/{first['id']}/cancel", headers=OPERATOR)
    _release(client)
    assert _read(client, second)["status"] == "planning" and _holder(ref) == second["id"]


def test_the_api_refuses_a_wait_it_cannot_keep(planned):  # noqa: F811
    client, _, github, _, _ = planned
    first, _ = _labeled(client, github, ["Crash on save"])
    client.post(f"/v1/goals/{first['id']}/cancel", headers=OPERATOR)
    live, _ = _labeled(client, github, ["Slow export"])
    label = {"label": "mh:x"}

    assert _post(client, start_after=[first["id"]], **label).status_code == 422
    assert _post(client, start_after=["g-000000000000"], **label).status_code == 422
    assert _post(client, start_after=[live["id"]], start=False, **label).status_code == 422
    assert _post(client, start_after=[live["id"]], **label).status_code == 201
