"""A goal from a document reviews it before it plans it, and stops after the stage its owner picked
(planner/document_review.py, planner/goal_types.py). These tests need Postgres."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from meta_harness import ai, db, said, skill_chain
from meta_harness.config import store as config_store
from meta_harness.planner import document_lives, document_review, goal_types, planning_spend, review_run, specs, store

from . import document_reviews
from .test_planner import OPERATOR, REPO, migrated, registry  # noqa: F401
from .test_planning import _planned, draft
from .test_planning import world  # noqa: F401

pytestmark = pytest.mark.db

SPEC, BLOCKS, ASKS = document_reviews.SPEC, document_reviews.BLOCKS, document_reviews.ASKS
PLAIN = {
    "purpose": "People take their own data out of the product.",
    "problem": "Anyone could export anyone's data.",
    "fix": "Decide who may export it.",
    "plain_ok": True,
}
_goal, _read, _needs, _reviews = (
    document_reviews.goal,
    document_reviews.read,
    document_reviews.needs,
    document_reviews.reviews,
)


def _save(goal: dict, text: str) -> None:
    """The document changes where it lives: for an upload, its saved copy."""
    with db.session(autocommit=True) as conn:
        specs.save(conn, goal["id"], "exports.md", text, "dave", specs.Lives(specs.UPLOAD))


def test_a_goal_from_a_document_starts_in_review_with_one_review_run_of_its_text(world):  # noqa: F811
    client, events, _, tasks = world

    goal = _goal(client)

    assert goal["status"] == "reviewing"
    [task] = _reviews(tasks, goal)
    version = document_lives.version(SPEC)
    assert task["external_ref"] == f"document-review:{goal['id']}:{version}" and task["task_type"] == "plan"
    assert task["description"].startswith(review_run.skill_text(document_review.DOCUMENT))
    assert "   3  Users export their data as CSV, one row per record." in task["description"], "numbered lines"
    assert "It is an upload" in task["description"]
    assert not [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t not in _reviews(tasks, goal)]
    read = _read(client, goal)
    assert (read["stages"], read["stage"], read["stop"], read["ending"]) == (
        ["review", "improve", "plan", "build"],
        "review",
        "build",
        None,
    )
    assert read["moves"] == ["cancel", "change", "follow_up"], "a reviewing goal offers only Cancel of its own moves"
    assert read["awaited"]["tasks"]["kind"] == "goal_review_awaited"
    [row] = document_review.rows(goal["id"])
    assert (row["version"], row["state"], row["read_from"], row["asked_by"]) == (
        version,
        "running",
        "the uploaded copy",
        "",
    )


def test_a_document_longer_than_planning_reads_is_cut_and_the_prompt_and_page_say_so(world, monkeypatch):  # noqa: F811
    from meta_harness.planner import planning

    client, _, _, tasks = world
    assert document_review.shown_chars() == int(planning.settings().get("spec_chars", specs.PROMPT_CHARS))
    monkeypatch.setattr(document_review, "shown_chars", lambda: 40)

    goal = _goal(client)

    [task] = _reviews(tasks, goal)
    assert "This prompt holds only the document's first 40 characters." in task["description"]
    assert "one row per record" not in task["description"], "the end of the document is not in the prompt"
    review = client.get(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).json()["review"]
    assert review["shown_chars"] == 40
    monkeypatch.setattr(document_review, "shown_chars", lambda: 10_000)
    assert (
        client.get(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).json()["review"]["shown_chars"] is None
    )
    assert "This prompt holds only" not in document_review.prompt(goal, {**_saved_item(goal)}, [], "skill", 10_000)


def _saved_item(goal: dict) -> dict:
    return document_review.item_of(specs.of(goal["id"]) or {})


def test_a_review_the_spend_count_stops_says_review_again_starts_it_again(world, monkeypatch):  # noqa: F811
    from decimal import Decimal

    client, events, _, tasks = world
    goal = _goal(client, stop="review")
    monkeypatch.setattr(planning_spend, "unasked", lambda *_, **__: Decimal("13"))
    found = planning_spend.refusal(
        {**goal, "max_usd": None}, {"max_unasked_usd": "12"}, tasks, events, again=document_review.DOCUMENT.restarts
    )

    assert found and found.endswith("without asking. Review again on the goal's page starts the count again")
    assert "Plan again" not in found


def test_the_review_uses_the_task_policys_reviewers_in_order(world):  # noqa: F811
    client, _, _, tasks = world

    goal = _goal(client)

    policy = [str(r) for r in config_store.current_document("task_policy")["review"]["reviewers"]]
    assert policy, "the shipped task policy names its pull request reviewers"
    [task] = _reviews(tasks, goal)
    assert task["pin"] == ",".join(policy)
    assert document_review.rows(goal["id"])[0]["reviewer"] == policy[0]


def test_a_version_is_reviewed_once_and_a_new_version_gets_its_own_review(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="review")
    document_reviews.ends(client, events, tasks, goal, BLOCKS)

    document_reviews.turn(client)
    document_reviews.turn(client)
    assert len(_reviews(tasks, goal)) == 1, "one review for one version, however many passes"

    _save(goal, SPEC + "\nOnly the data's owner may export it.\n")
    document_reviews.turn(client)
    document_reviews.turn(client)
    reviews = _reviews(tasks, goal)
    assert len(reviews) == 2 and reviews[1]["external_ref"].endswith(document_lives.version(_saved(goal)))
    assert "d1-1: It never says who may export." in reviews[1]["description"], "told its earlier findings"


def _saved(goal: dict) -> str:
    return str(specs.of(goal["id"])["text"])


def test_stop_after_review_ends_reviewed_ready_to_build_with_no_blocking_finding(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="review")
    assert _read(client, goal)["awaited"]["tasks"]["kind"] == "goal_review_only_awaited"

    ended = document_reviews.ends(client, events, tasks, goal, {**BLOCKS, "findings": BLOCKS["findings"][1:]})

    assert (ended["status"], ended["stage"], ended["stop"]) == ("paused", "review", "review")
    assert (ended["ending"], ended["ending_said"]) == ("reviewed", "Reviewed: ready to build")
    assert ended["moves"] == [
        "improve_document",
        "plan_document",
        "plan_build_document",
        "cancel",
        "change",
        "follow_up",
    ], "a button for each later stop and Cancel: no Start or Resume"
    [need] = _needs(client, goal)
    assert need["action"] == "improve_document"
    assert need["what"] == said.stopped_said("reviewed", fixes=False), "only its author answers the advice's question"
    assert _reviews(tasks, goal)[0]["status"] == "closed" and len(_reviews(tasks, goal)) == 1
    assert _saved(goal) == SPEC, "a review changes nothing in the document"
    assert not [
        t
        for t in tasks.tasks.values()
        if t.get("goal_id") == goal["id"] and t["task_type"] == "plan" and not document_reviews.is_review(t)
    ]
    found = client.get(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).json()["review"]
    assert found["standing"] == "passed" and found["counts"]["advice"] == 1 and found["counts"]["open"] == 0
    assert [(f["id"], f["kind"], f["asks"], f["line"]) for f in found["findings"]] == [("d1-1", "quality", True, 1)]
    assert found["groups"] == {"blocking": [], "advice": ["d1-1"], "fixed": [], "dismissed": []}, "picked by id"


def test_a_dismissed_finding_is_grouped_as_dismissed_and_no_longer_blocks(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="review")
    document_reviews.ends(client, events, tasks, goal, BLOCKS)

    assert review_run.settle(document_review.DOCUMENT, goal["id"], ["d1-2"], review_run.DISMISSED) == 1

    found = client.get(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).json()["review"]
    assert found["groups"] == {"blocking": ["d1-1"], "advice": [], "fixed": [], "dismissed": ["d1-2"]}


def test_a_blocking_finding_waits_with_review_again_and_accept_as_it_is(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="review")

    waiting = document_reviews.ends(client, events, tasks, goal, BLOCKS)

    assert (waiting["status"], waiting["ending"]) == ("reviewing", None)
    [need] = _needs(client, goal)
    assert need["action"] == "review_document" and need["blocking"] == 1
    assert need["asks"] == "Decide on the document's review"
    assert "found 1 problem that blocks" in need["what"]
    assert need["improve"] and "Improve the document" not in need["what"]
    assert set(need["buttons"]) == {"improve", "review", "accept"}
    assert "applies the finding," in need["buttons"]["improve"], "the other one is a question no one has answered"
    assert need["buttons"]["accept"] == "The goal ends with 1 problem open."
    assert waiting["standing"]["state"] == "needs_you"
    found = client.get(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).json()["review"]
    assert found["standing"] == "blocked" and found["counts"]["open"] == 1
    blocking = found["findings"][0]
    assert (blocking["kind"], blocking["severity"], blocking["says"]) == (
        "completeness",
        "blocking",
        "It never says who may export.",
    )
    assert blocking["change"] == "Only the data's owner may export it." and blocking["tasks"] == ["exports.md"]

    accepted = client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR)

    assert accepted.status_code == 200, accepted.text
    ended = accepted.json()
    assert (ended["status"], ended["ending"], ended["ending_said"]) == (
        "paused",
        "accepted",
        "Accepted with 1 open finding",
    )
    assert ended["moves"] == [
        "improve_document",
        "plan_document",
        "plan_build_document",
        "cancel",
        "change",
        "follow_up",
    ]
    assert ("document_review_accepted", {"goal_id": goal["id"], "open": 1}) in events.events
    assert client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR).status_code == 409


def test_review_again_reviews_the_same_version_again_as_its_next_round_and_restarts_the_round_count(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="review")
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    version = document_review.rows(goal["id"])[-1]["version"]

    again = client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR)

    assert again.status_code == 200, again.text
    asked = _reviews(tasks, goal)[-1]
    assert asked["external_ref"].startswith(f"document-review-asked:{goal['id']}:{version}:round-2")
    [row] = document_review.rows(goal["id"])
    assert (row["round"], row["state"], row["asked_by"]) == (2, "running", "dave"), "one row, its next round"
    assert row["findings"], "the row keeps the first round's findings"
    assert "d1-1" in asked["description"], "the reviewer is told the earlier findings"
    assert not planning_spend.is_unasked(asked), "a person's asking is theirs to pay for"
    assert document_review.unasked_since_asked(document_review.rows(goal["id"])) == 0, "the round count starts again"

    running = client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR)
    assert running.status_code == 409 and "running now" in running.json()["detail"]


def _ids(goal: dict) -> list[str]:
    return [f["id"] for r in document_review.rows(goal["id"]) for f in r["findings"]]


def test_two_review_again_presses_on_one_version_each_review_the_next_round_with_findings_of_their_own(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="review")
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    version = document_lives.version(SPEC)

    client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    again = client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR)

    assert again.status_code == 200, again.text
    assert f"{version}:round-3:" in _reviews(tasks, goal)[-1]["external_ref"], "the third round, not a second"
    settled = [{"id": "d2-1", "fixed": True}]
    document_reviews.ends(client, events, tasks, goal, {**document_reviews.CLEAN, "previous": settled})
    [row] = document_review.rows(goal["id"])
    assert row["round"] == 3
    assert _ids(goal) == ["d1-1", "d1-2", "d2-1", "d2-2"], "each finding's id names one finding"
    status = {f["id"]: f["status"] for f in row["findings"]}
    assert (status["d1-1"], status["d2-1"]) == (review_run.OPEN, review_run.FIXED), "only the one named is settled"
    assert document_review.current(goal["id"])["rounds"] == 3


def test_a_new_version_after_review_again_is_reviewed_as_the_round_after_the_last(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="review")
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)

    _save(goal, SPEC + "\nOnly the data's owner may export it.\n")
    document_reviews.turn(client)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)

    found = document_review.rows(goal["id"])
    assert [(r["version"], r["round"]) for r in found] == [
        (document_lives.version(SPEC), 2),
        (document_lives.version(_saved(goal)), 3),
    ], "rounds go up across versions, so the newest review is the last row"
    assert _ids(goal) == ["d1-1", "d1-2", "d2-1", "d2-2", "d3-1", "d3-2"]
    assert document_review.current(goal["id"])["version"] == document_lives.version(_saved(goal))


def test_muxxy_starts_at_most_the_round_limit_of_reviews_unasked(world, monkeypatch):  # noqa: F811
    client, events, _, tasks = world
    assert goal_types.round_limit() == 2, "the spec type's round limit, from config/goal_types.json"
    goal = _goal(client, stop="review")
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _save(goal, SPEC + "\nSecond.\n")
    document_reviews.turn(client)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    assert len(_reviews(tasks, goal)) == 2

    _save(goal, SPEC + "\nThird.\n")
    document_reviews.turn(client)
    assert len(_reviews(tasks, goal)) == 2, "two reviews started unasked: no third until a person asks"
    assert [n["action"] for n in _needs(client, goal)] == ["review_document"]

    assert client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).status_code == 200
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _save(goal, SPEC + "\nFourth.\n")
    document_reviews.turn(client)
    assert len(_reviews(tasks, goal)) == 4, "a person's Review again starts the count again"


def test_a_bad_round_limit_falls_back_to_two_and_says_so(monkeypatch, tmp_path):
    bad = tmp_path / "goal_types.json"
    bad.write_text('{"spec": {"round_limit": 0}}')
    monkeypatch.setattr(goal_types, "SETTINGS_PATH", bad)
    goal_types.check_settings()
    assert goal_types.round_limit() == 2


def test_plan_this_document_plans_it_and_stops_after_its_plan(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="review")
    document_reviews.ends(client, events, tasks, goal)
    # Improve this document comes first: a review with nothing to fix ends the improve stage at once.
    improved = client.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR)
    assert improved.status_code == 200, improved.text
    stopped = _read(client, goal)
    assert (stopped["status"], stopped["stage"], stopped["stop"], stopped["ending"]) == (
        "paused",
        "improve",
        "improve",
        "reviewed",
    )
    assert stopped["moves"] == ["plan_document", "plan_build_document", "cancel", "change", "follow_up"]

    planned = client.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR)

    assert planned.status_code == 200, planned.text
    moved = _read(client, goal)
    assert (moved["status"], moved["stage"], moved["stop"]) == ("planning", "plan", "plan")
    moves = [payload for kind, payload in events.events if kind == "goal_stage_moved"]
    assert moves == [
        {"goal_id": goal["id"], "from": "review", "to": "review", "ending": "reviewed"},
        {"goal_id": goal["id"], "from": "review", "to": "improve"},
        {"goal_id": goal["id"], "from": "improve", "to": "improve", "ending": "reviewed"},
        {"goal_id": goal["id"], "from": "improve", "to": "plan"},
    ], "one event for each move, each stop included"
    _planned(client, events, tasks, goal, [draft("csv")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    stopped = _read(client, goal)
    assert (stopped["status"], stopped["ending"], stopped["ending_said"]) == ("paused", "planned", "Planned")
    assert stopped["moves"][0] == "build"


def test_an_accepted_document_is_planned_with_its_open_findings_in_the_plan_prompt(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client)
    document_reviews.ends(client, events, tasks, goal, ASKS)

    assert client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR).status_code == 200

    moved = _read(client, goal)
    assert (moved["status"], moved["stage"], moved["stop"]) == ("planning", "plan", "build")
    [plan] = [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["status"] == "queued"]
    assert "the findings below are still open" in plan["description"]
    assert "names the finding's id" not in plan["description"]
    assert "never sees the finding's id" in plan["description"]
    assert "- d1-1 (blocking): It never says who may export. Who may export it?" in plan["description"]


def test_stop_after_build_reviews_plans_then_builds(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client)

    moved = document_reviews.passed(client, events, tasks, goal)

    assert (moved["stage"], moved["stop"]) == ("plan", "build")
    _planned(client, events, tasks, goal, [draft("csv")])
    assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
    built = _read(client, goal)
    assert (built["status"], built["stage"], built["ending"]) == ("active", "build", None)


def test_stop_after_plan_reviews_then_stops_after_its_plan(world):  # noqa: F811
    client, events, _, tasks = world
    for sent in ({"stop": "plan"},):
        goal = _goal(client, **sent)
        assert goal["stop"] == "plan" and goal["status"] == "reviewing"
        document_reviews.passed(client, events, tasks, goal)
        _planned(client, events, tasks, goal, [draft("csv")])
        assert client.post(f"/v1/goals/{goal['id']}/approve", headers=OPERATOR).status_code == 200
        stopped = _read(client, goal)
        assert (stopped["status"], stopped["ending"], stopped["moves"]) == (
            "paused",
            "planned",
            ["build", "cancel", "change", "follow_up"],
        )


def test_a_stop_the_type_does_not_offer_is_refused(world):  # noqa: F811
    client, *_ = world
    body = {"statement": "Fix the export", "repos": [REPO], "label": "bug", "stops_after": "review"}

    refused = client.post("/v1/goals", json=body, headers=OPERATOR)

    assert refused.status_code == 422 and "can't stop after its review stage" in refused.text


def test_a_goal_paused_in_review_resumes_to_reviewing(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client)

    paused = client.post(f"/v1/goals/{goal['id']}/pause", headers=OPERATOR)
    assert paused.status_code == 200 and _read(client, goal)["stage"] == "review"
    document_reviews.turn(client)
    assert len(_reviews(tasks, goal)) == 1, "a paused goal's review is not started again"

    resumed = client.post(f"/v1/goals/{goal['id']}/resume", headers=OPERATOR)

    assert resumed.status_code == 200, resumed.text
    assert _read(client, goal)["status"] == "reviewing", "never planning: no goal skips its review"


def test_a_goal_stopped_after_a_stage_cannot_be_completed(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="review")
    document_reviews.ends(client, events, tasks, goal)

    refused = client.post(f"/v1/goals/{goal['id']}/complete", headers=OPERATOR)

    assert refused.status_code == 409 and "stopped after a stage" in refused.json()["detail"]
    assert _read(client, goal)["status"] == "paused"


def test_cancel_works_in_reviewing_and_reopen_goes_back_to_the_review(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client)
    [review] = _reviews(tasks, goal)

    canceled = client.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR)

    assert canceled.status_code == 200, canceled.text
    assert canceled.json()["status"] == "canceled" and tasks.tasks[review["id"]]["status"] in ("canceled", "canceling")
    reopened = client.post(f"/v1/goals/{goal['id']}/reopen", headers=OPERATOR)
    assert reopened.status_code == 200 and _read(client, goal)["status"] == "reviewing"


def test_plan_again_and_a_saved_change_in_review_say_to_change_the_document(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client)

    replan = client.post(f"/v1/goals/{goal['id']}/replan", json={"note": "Add PDF."}, headers=OPERATOR)
    assert replan.status_code == 409 and "Change the document where it lives" in replan.json()["detail"]

    changed = client.post(f"/v1/goals/{goal['id']}/changes", json={"text": "Add PDF too."}, headers=OPERATOR)
    assert changed.status_code in (200, 201), changed.text
    assert any("press Review again" in said for said in changed.json().get("said") or [])
    assert _read(client, goal)["status"] == "reviewing"


def test_a_review_that_could_not_start_waits_with_review_again(world, monkeypatch):  # noqa: F811
    client, events, _, tasks = world
    monkeypatch.setattr(review_run, "policy_reviewers", lambda: [])

    goal = _goal(client)

    assert not _reviews(tasks, goal)
    [need] = _needs(client, goal)
    assert need["action"] == "review_document" and "no pull request reviewer is set" in need["what"]
    found = client.get(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).json()["review"]
    assert (found["started"], found["standing"]) == (False, "unfinished")


def test_accepting_a_document_whose_review_never_ran_ends_accepted_without_a_review(world, monkeypatch):  # noqa: F811
    client, events, _, tasks = world
    monkeypatch.setattr(review_run, "policy_reviewers", lambda: [])
    goal = _goal(client, stop="review")

    accepted = client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR)

    assert accepted.status_code == 200, accepted.text
    ended = _read(client, goal)
    assert (ended["status"], ended["ending"], ended["ending_said"]) == (
        "paused",
        "unreviewed",
        "Accepted without a review",
    ), "never 'Accepted with 0 open findings': no review looked at the document"
    assert ended["moves"] == [
        "improve_document",
        "plan_document",
        "plan_build_document",
        "cancel",
        "change",
        "follow_up",
    ]
    [need] = _needs(client, goal)
    assert need["what"] == said.stopped_said("unreviewed", fixes=False), "no review, so nothing to fix"
    assert "nothing in it to fix" in need["what"]


def test_accept_while_a_review_runs_says_the_review_is_running(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client, stop="review")
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR)

    refused = client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR)

    assert refused.status_code == 409 and refused.json()["detail"] == said.DOCUMENT_REVIEW_RUNNING
    assert _read(client, goal)["status"] == "reviewing"


def test_a_goal_paused_in_its_review_cannot_be_completed(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client)
    client.post(f"/v1/goals/{goal['id']}/pause", headers=OPERATOR)

    refused = client.post(f"/v1/goals/{goal['id']}/complete", headers=OPERATOR)

    assert refused.status_code == 409 and refused.json()["detail"] == said.IN_REVIEW_NOT_MET
    assert "Resume it" in said.IN_REVIEW_NOT_MET, "the error says what to do next"
    assert (_read(client, goal)["status"], _read(client, goal)["stage"]) == ("paused", "review")


def test_a_goal_paused_in_its_improve_stage_cannot_be_completed(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client)
    assert document_reviews.ends(client, events, tasks, goal, BLOCKS)["stage"] == "improve"
    assert client.post(f"/v1/goals/{goal['id']}/pause", headers=OPERATOR).status_code == 200

    refused = client.post(f"/v1/goals/{goal['id']}/complete", headers=OPERATOR)

    assert refused.status_code == 409 and refused.json()["detail"] == said.IN_REVIEW_NOT_MET
    assert (_read(client, goal)["status"], _read(client, goal)["stage"]) == ("paused", "improve")


def test_the_document_is_read_where_it_lives_before_each_review_and_the_plan(world, monkeypatch):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client)
    document_reviews.ends(client, events, tasks, goal, ASKS)
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.goal_spec SET source = 'file', repo = %s, path = 'docs/exports.md' WHERE goal_id = %s",
            (REPO, goal["id"]),
        )
    where = f"{REPO} docs/exports.md at commit abc"
    texts = iter([SPEC + "\nOnly the owner exports.\n", SPEC + "\nOnly the owner exports, as CSV.\n"])
    read: list[str] = []

    async def from_the_repo(self, goal, spec):
        read.append(spec["path"])
        return document_review.document_lives.Read(next(texts), where)

    monkeypatch.setattr(document_review.document_lives.File, "read", from_the_repo)

    assert client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).status_code == 200

    saved = specs.of(goal["id"])
    assert saved["text"].endswith("Only the owner exports.\n") and (saved["source"], saved["path"]) == (
        "file",
        "docs/exports.md",
    )
    assert document_review.rows(goal["id"])[-1]["read_from"] == where
    assert (
        f"It is a file in a repo: docs/exports.md in {REPO}, read from {where}."
        in _reviews(tasks, goal)[-1]["description"]
    )
    # The second review finds the earlier findings settled, so the goal goes on to its plan.
    settled = [{"id": "d1-1", "fixed": True}]
    document_reviews.ends(client, events, tasks, goal, {**document_reviews.CLEAN, "previous": settled})

    assert read == ["docs/exports.md", "docs/exports.md"], "once before the review, once before the plan"
    assert specs.of(goal["id"])["text"].endswith("as CSV.\n")
    [plan] = [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["status"] == "queued"]
    assert "Only the owner exports, as CSV." in plan["description"], "the plan reads the document as it is now"


def test_plan_again_reads_the_document_where_it_lives_before_its_run_starts(world, monkeypatch):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client)
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.goal_spec SET source = 'file', repo = %s, path = 'docs/exports.md' WHERE goal_id = %s",
            (REPO, goal["id"]),
        )
    texts = [SPEC + "\nOnly the owner exports.\n", SPEC + "\nOnly the owner exports, once a day.\n"]
    read: list[str] = []

    async def from_the_repo(self, goal, spec):
        read.append(spec["path"])
        return document_review.document_lives.Read(texts[min(len(read), len(texts)) - 1], "the repo")

    monkeypatch.setattr(document_review.document_lives.File, "read", from_the_repo)
    document_reviews.passed(client, events, tasks, goal)
    _planned(client, events, tasks, goal, [draft("csv")])
    assert len(read) == 1, "before the first plan"

    again = client.post(f"/v1/goals/{goal['id']}/replan", headers=OPERATOR)

    assert again.status_code == 202, again.text
    assert len(read) == 2, "once more, before Plan again's run"
    assert specs.of(goal["id"])["text"].endswith("once a day.\n")
    [plan] = [t for t in tasks.tasks.values() if t.get("goal_id") == goal["id"] and t["status"] == "queued"]
    assert "Only the owner exports, once a day." in plan["description"], "Plan again plans the document as it is now"


def test_the_document_runs_through_the_shared_review_run_as_its_second_subject(world):  # noqa: F811
    """The review run's own steps, with the document as its subject: one read-only task for a version, its findings
    recorded and given to the document's step, a cancel that keeps what was recorded, and a settle."""
    client, events, _, tasks = world
    goal = _goal(client, stop="review")
    [first] = _reviews(tasks, goal)
    item = document_review.item_of(specs.of(goal["id"]))
    assert asyncio.run(review_run.start(document_review.DOCUMENT, _read(client, goal), item, tasks, events)) is None

    events.emit("review_submitted", BLOCKS, task_id=first["id"])
    first["status"] = "closed"
    stepped: list[dict] = []

    async def step(collected: dict) -> None:
        stepped.append(collected)

    collected = asyncio.run(review_run.collect(document_review.DOCUMENT, _read(client, goal), tasks, events, step))
    assert collected["state"] == "done" and [f["id"] for f in collected["findings"]] == ["d1-1", "d1-2"]
    assert stepped == [collected]
    assert (
        "document_review_finished",
        {
            "goal_id": goal["id"],
            "version": item["version"],
            "round": 1,
            "state": "done",
            "findings": 2,
            "blocking": 1,
        },
    ) in events.events

    _save(goal, SPEC + "\nSecond.\n")
    second = asyncio.run(
        review_run.start(
            document_review.DOCUMENT, _read(client, goal), document_review.item_of(specs.of(goal["id"])), tasks, events
        )
    )
    canceled = review_run.cancel(document_review.DOCUMENT, goal["id"], tasks, events, "dave", "the goal was canceled")
    assert tasks.tasks[second["id"]]["status"] == "canceled" and canceled["state"] == "canceled"
    assert review_run.settle(document_review.DOCUMENT, goal["id"], ["d1-1"], review_run.DISMISSED) == 1
    assert [f["status"] for f in document_review.rows(goal["id"])[0]["findings"]] == ["dismissed", "open"]


def test_a_stage_move_is_one_update_on_the_stage_it_read_and_a_repeat_changes_nothing(world):  # noqa: F811
    client, events, *_ = world
    goal = _goal(client)

    read = _row(goal)

    first = goal_types.advance(read, "plan", "dave", events)
    again = goal_types.advance(read, "plan", "dave", events)

    assert first is not None and first["status"] == "planning" and again is None
    assert [p for kind, p in events.events if kind == "goal_stage_moved"] == [
        {"goal_id": goal["id"], "from": "review", "to": "plan"}
    ]
    with pytest.raises(goal_types.StageError):
        goal_types.advance(first, "review", "dave", events)


def _row(goal: dict) -> dict:
    with db.session() as conn:
        return store.get(conn, goal["id"])


def test_a_stop_pauses_the_goal_at_its_stage_with_how_it_ended_in_one_event(world):  # noqa: F811
    client, events, *_ = world
    goal = _goal(client, stop="review")

    stopped = goal_types.advance(_row(goal), goal_types.STOP, "dave", events, goal_types.ACCEPTED, 2)

    assert stopped is not None and stopped["status"] == "paused"
    shown = _read(client, goal)
    assert (shown["stage"], shown["ending"], shown["ending_said"]) == (
        "review",
        "accepted",
        "Accepted with 2 open findings",
    )
    assert [p for kind, p in events.events if kind == "goal_stage_moved"] == [
        {"goal_id": goal["id"], "from": "review", "to": "review", "ending": "accepted"}
    ]
    assert goal_types.advance(_row(goal), goal_types.IMPROVE, "dave", events) is not None, "its button moves it on"
    assert _read(client, goal)["stop"] == "improve", "the stop moves on with it"


def test_a_goal_that_stops_after_its_plan_is_never_stopped_in_its_review(world):  # noqa: F811
    client, events, *_ = world
    goal = _goal(client, stop="plan")

    with pytest.raises(goal_types.StageError):
        goal_types.advance(_row(goal), goal_types.STOP, "dave", events, goal_types.REVIEWED)


def test_the_findings_an_epic_or_issue_gets_mark_advice_as_a_suggestion_as_the_goal_page_does():
    collected = {
        "summary": "Two gaps.",
        "findings": [
            {"id": "d1-1", "severity": review_run.BLOCKING, "tasks": [], "says": "No owner.", "change": "Name one."},
            {
                "id": "d1-2",
                "severity": review_run.ADVICE,
                "tasks": ["Roles"],
                "line": 4,
                "says": "Vague.",
                "asks": True,
                "change": "Which roles?",
            },
        ],
    }

    assert document_review.findings_text(collected).splitlines() == [
        "Two gaps.",
        "- d1-1, Blocks: No owner. Fix: Name one.",
        "- d1-2, Suggestion (Roles, line 4): Vague. Question: Which roles?",
    ]

    collected["findings"][1] |= PLAIN
    assert document_review.findings_text(collected).splitlines()[2:] == [
        f"- d1-2, Suggestion (Roles, line 4): **What it is for:** {PLAIN['purpose']}",
        f"  **The problem:** {PLAIN['problem']}",
        f"  **Your choice:** {PLAIN['fix']}",
        "",
        "  **More detail:** Vague. Question: Which roles?",
    ], "its plain lines come first, where they are given"


def test_a_gap_that_names_a_finding_id_says_the_findings_words_instead(world):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client)
    document_reviews.ends(client, events, tasks, goal, ASKS)

    gaps, choices = document_review.in_words(
        goal["id"], ["Review finding d1-1: assumed anyone may export", "Other d1-10"], {"See d1-1": ["a", "b"]}
    )

    words = "It never says who may export."
    assert gaps == [f"Review finding {words}: assumed anyone may export", "Other d1-10"]
    assert choices == {f"See {words}": ["a", "b"]}

    [row] = document_review.rows(goal["id"])
    review_run.write(document_review.DOCUMENT, goal["id"], row["version"], findings=[row["findings"][0] | PLAIN])
    [gap], _ = document_review.in_words(goal["id"], ["Settle d1-1 first"], {})
    assert gap == f"Settle {PLAIN['problem']} first", "its problem line, where its lines passed"


async def test_a_document_finding_is_served_with_its_lines_its_answers_and_its_evidence_whole(world, monkeypatch):  # noqa: F811
    client, events, _, tasks = world
    goal = _goal(client)
    asked = AsyncMock(return_value=ai.Answer(data={**PLAIN, "problem": "Written."}, model="m", usd="0", raw={}))
    monkeypatch.setattr(skill_chain, "ask", asked)
    body = "[completeness] It never says who may export. Question: Who may export it?"
    options = [{"answer": who, "changes": f"Only {who} may.", "keeps": who == "owners"} for who in ("owners", "admins")]
    given = {"path": "exports.md", "line": 3, "body": body, "options": options, "recommended": 1}
    fix = {"path": "exports.md", "line": 1, "body": "[quality] Name it. Fix: Export.", "options": options}

    document_reviews.ends(client, events, tasks, goal, {"summary": "", "findings": [given | PLAIN, fix]})

    served = client.get(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).json()["review"]["findings"]
    assert {k: served[0][k] for k in PLAIN} == PLAIN and served[0]["options"] == options
    assert (served[0]["recommended"], served[0]["asks"]) == (1, True)
    assert (served[0]["says"], served[0]["change"]) == ("It never says who may export.", "Who may export it?")
    assert served[1]["problem"] == "Written." and "options" not in served[1], "only a question offers a choice"
    asked.assert_awaited_once()
    assert "# Exports" in str(asked.await_args_list[-1].args[4]), "the writer reads the passage the finding is about"
