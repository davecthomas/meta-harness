# Created by the meta-harness in run t-69afc756a986:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""Start after: a goal saved to wait for other goals starts by itself once they end, takes the issues they
held, and may be started at once. The API runs against Postgres with fakes for the tracker and the Task API."""

import dataclasses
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


def _moves(events, goal: dict) -> int:
    """How many goal_changed events the goal has: a move between paused and planning records one."""
    return sum(1 for kind, payload in events.events if kind == "goal_changed" and payload.get("goal_id") == goal["id"])


def _starts(client, goal: dict) -> list[dict]:
    """The Start now needs of a waiting goal."""
    found = client.get("/v1/needs", headers=OPERATOR).json()["needs"]
    return [n for n in found if n["action"] == "resume" and n["goal_id"] == goal["id"]]


def test_a_waiting_goal_listed_as_due_is_not_started_once_its_wait_is_no_longer_over(planned):  # noqa: F811
    """The release reads each goal again when its turn comes. The goal it waits for may have been reopened since the
    turn listed it as due: it waits on, by the rule that listed it."""
    client, _, github, tasks, _ = planned
    first, _ = _labeled(client, github, ["Crash on save"])
    second, _ = _labeled(client, github, ["Slow export"], start_after=[first["id"]])

    # As a turn listed it while the first goal had ended. That goal is open now.
    client.portal.call(client.app.state.release_waiting, lambda: [{"id": second["id"]}])

    assert _read(client, second)["status"] == "paused" and not _plans(tasks, second)
    assert _read(client, second)["start_after"] == [first["id"]]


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

    assert not _starts(client, second)

    assert client.post(f"/v1/goals/{first['id']}/pause", headers=OPERATOR).status_code == 200

    [need] = _starts(client, second)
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


@pytest.mark.parametrize(("status", "said"), [("stalled", "stalled"), ("budget_exhausted", "out of budget")])
def test_an_awaited_goal_stalled_or_out_of_budget_raises_the_start_now_need_as_a_paused_one_does(
    planned,  # noqa: F811
    status: str,
    said: str,
):
    client, _, github, _, _ = planned
    first, _ = _labeled(client, github, ["Crash on save"])
    second, _ = _labeled(client, github, ["Slow export"], start_after=[first["id"]])
    assert not _starts(client, second)

    # Only a goal under way stalls or runs out of budget, so it gets there with an approved plan.
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.goal SET status = %s, plan_approved_at = now() WHERE id = %s", (status, first["id"])
        )

    [need] = _starts(client, second)
    assert need["asks"] == "Start now"
    assert need["what"] == f"{second['statement']} waits for {first['statement']}, which is {said}."


def _needs(client, goal: dict) -> list[dict]:
    """Every need of one goal, as the served list has them."""
    found = client.get("/v1/needs", headers=OPERATOR).json()["needs"]
    return [n for n in found if n["goal_id"] == goal["id"]]


def test_a_goal_that_waits_only_for_an_issue_a_paused_goal_holds_is_sent_to_that_goal_not_offered_start_now(
    planned,  # noqa: F811
):
    """Start now claims only the issues of a goal that ended. With nothing else to plan, it always refused: the
    button that ends the wait opens the goal that holds the issue instead."""
    client, _, github, tasks, _ = planned
    first, ref = _held(client, github)
    second = _post(client, refs=[ref], start_after=[first["id"]], statement="Speed up the export").json()
    assert client.post(f"/v1/goals/{first['id']}/pause", headers=OPERATOR).status_code == 200

    [need] = _needs(client, second)

    assert (need["action"], need["awaited_id"]) == ("awaited_stopped", first["id"])
    assert need["asks"] == "Decide on the goal it waits for"
    assert need["what"] == (
        "Speed up the export waits to take issues that Fix the console holds, and Fix the console is paused. "
        "Starting this goal now would find nothing to plan."
    )
    # The need it replaces, Start now, still refuses: the issue stays with the paused goal.
    assert client.post(f"/v1/goals/{second['id']}/resume", headers=OPERATOR).status_code == 409
    assert _holder(ref) == first["id"] and not _plans(tasks, second)


@pytest.mark.parametrize("own", ["text", "label"], ids=["plans from text", "has a label"])
def test_a_waiting_goal_with_its_own_text_or_label_is_still_offered_start_now_when_its_awaited_goal_stops(
    planned,  # noqa: F811
    own: str,
):
    """Its start plans from its own words, or from its label's issues, whoever holds the issue it waits for."""
    client, _, github, tasks, _ = planned
    first, ref = _held(client, github)
    label = f"mh:{uuid.uuid4().hex[:8]}"
    github.add(REPO, _number(), labels=[label], body="Do it.\n\n## Acceptance checks\n- make test", title="Labeled")
    mine = {"modality": "feature"} if own == "text" else {"label": label}
    second = _post(client, refs=[ref], start_after=[first["id"]], **mine).json()
    assert client.post(f"/v1/goals/{first['id']}/pause", headers=OPERATOR).status_code == 200

    assert [need["action"] for need in _needs(client, second)] == ["resume"]
    assert client.post(f"/v1/goals/{second['id']}/resume", headers=OPERATOR).status_code == 200
    assert _plans(tasks, second)


def test_a_waiting_goal_whose_issue_a_third_goal_holds_stays_put_until_that_goal_lets_it_go(planned):  # noqa: F811
    client, events, github, tasks, _ = planned
    first, ref = _held(client, github)
    second = _post(client, refs=[ref], start_after=[first["id"]]).json()
    client.post(f"/v1/goals/{first['id']}/cancel", headers=OPERATOR)
    # The awaited goal has ended, and before the release pass runs, a third goal takes the issue.
    third = _post(client, refs=[ref]).json()
    assert _holder(ref) == third["id"]
    before = _moves(events, second)

    _release(client)
    _release(client)

    assert _moves(events, second) == before, "the waiting goal never moves while it has nothing to plan"
    kept = _read(client, second)
    assert kept["status"] == "paused" and kept["start_after"] == [first["id"]]
    assert kept["start_after_pending"] == [ref] and not _plans(tasks, second)
    # Its read names the goal that holds the issue, beside the goal it waited for.
    assert [(w["id"], w["holds"]) for w in kept["waits_for"]] == [(first["id"], []), (third["id"], [ref])]

    client.post(f"/v1/goals/{third['id']}/cancel", headers=OPERATOR)
    _release(client)

    started = _read(client, second)
    assert started["status"] == "planning" and started["start_after"] == [] and started["start_after_refs"] == []
    assert [link["ref"] for link in started["issues"]] == [ref]
    assert _holder(ref) == second["id"] and _plans(tasks, second)


def test_a_waiting_goal_whose_label_has_no_issue_when_its_wait_ends_stays_paused_and_is_not_started_again(
    planned,  # noqa: F811
):
    client, events, github, tasks, _ = planned
    first, _ = _labeled(client, github, ["Crash on save"])
    second, _ = _labeled(client, github, [], start_after=[first["id"]])
    client.post(f"/v1/goals/{first['id']}/cancel", headers=OPERATOR)

    _release(client)

    # Its start found nothing to plan: the wait has ended, and the goal stays paused as any goal started with
    # nothing to plan does.
    ended = _read(client, second)
    assert ended["status"] == "paused" and ended["start_after"] == [] and not _plans(tasks, second)
    before = _moves(events, second)
    _release(client)
    _release(client)
    assert _moves(events, second) == before


def test_a_start_that_finds_its_held_issue_closed_does_not_put_back_a_wait_that_is_due_again(planned):  # noqa: F811
    client, events, github, tasks, _ = planned
    awaited, pending = _held(client, github)
    picked = github.add(REPO, _number(), body="Do it.\n\n## Acceptance checks\n- make test", title="Picked")
    second = _post(client, refs=[picked, pending], start_after=[awaited["id"]]).json()
    assert _holder(picked) == second["id"] and _read(client, second)["start_after_pending"] == [pending]
    client.post(f"/v1/goals/{awaited['id']}/cancel", headers=OPERATOR)
    third = _post(client, refs=[pending]).json()
    # The issue it holds closed on the tracker while it waited; its record still says open.
    github.issues[picked] = dataclasses.replace(github.issues[picked], state="closed")

    _release(client)

    ended = _read(client, second)
    assert ended["status"] == "paused" and ended["start_after"] == [] and not _plans(tasks, second)
    assert _holder(pending) == third["id"]
    before = _moves(events, second)
    _release(client)
    _release(client)
    assert _moves(events, second) == before
