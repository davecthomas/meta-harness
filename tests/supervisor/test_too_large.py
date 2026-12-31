# Created by the meta-harness in run t-30372f9daa0d:run-1 on harness:pi-lean/claude:claude-sonnet-5-5.

"""One function says a failed task is too large for one run: the supervisor and auto_split both read it."""

import asyncio
import types

import pytest

from meta_harness.planner.tracker import Issue
from meta_harness.planner import auto_split
from meta_harness.supervisor import loop, too_large
from meta_harness.supervisor.rules import Facts, decide

TASK = {
    "id": "t-1",
    "status": "failed",
    "pr_url": None,
    "complexity": "medium",
    "external_ref": "jira:ABC-1",
    "status_reason": "run 1 on harness:pi/claude:sonnet ended for good: ended ERROR (max_turns): limit",
}
LINK = {"ref": "jira:ABC-1", "state": "open", "task_id": "t-1", "split_into": None, "dropped": False}


@pytest.fixture
def world(monkeypatch):
    state = {"tier": "standard", "over": True, "tried": 0}
    monkeypatch.setattr(loop, "last_tier", lambda events, task_id: state["tier"])
    monkeypatch.setattr(loop, "over_turns", lambda events, task: state["over"])
    monkeypatch.setattr(too_large.ledger, "tries_for_issue", lambda ref, remedy: state["tried"])
    monkeypatch.setattr(auto_split.ledger, "tries_for_issue", lambda ref, remedy: state["tried"])
    monkeypatch.setattr(too_large, "remedy_tries", lambda policy, remedy: 1)
    monkeypatch.setattr(auto_split, "remedy_tries", lambda policy, remedy: 1)
    monkeypatch.setattr(too_large.routing, "task_policy", lambda: {})
    monkeypatch.setattr(loop, "remedy_tries", lambda policy, remedy: 1)
    monkeypatch.setattr(loop.ledger, "tries", lambda task_id, remedy: 0)
    monkeypatch.setattr(loop.ledger, "gave_way", lambda task_id, remedy: False)
    monkeypatch.setattr(auto_split.routing, "task_policy", lambda: {})
    return state


def _facts(task: dict) -> dict:
    return loop.Supervisor._remedies_left(types.SimpleNamespace(events=None), task, True)  # type: ignore[arg-type]


def test_a_medium_task_past_its_turns_on_standard_is_split_in_one_call(world, monkeypatch):
    split: list = []
    recorded: list = []

    class Tasks:
        def list(self, statuses, goal_id, limit):
            return [TASK]

        def set_status(self, task_id, status, reason=None):
            return TASK

    class Events:
        def emit(self, *args, **kwargs):
            pass

    class Tracker:
        async def read(self, ref):
            return Issue(ref=ref, repo="o/r", number=1, title="Fix it", body="", labels=[], state="open")

    async def draft(issue, titles):
        return [{"title": "One", "body": "b"}, {"title": "Two", "body": "b"}], "m", "0.01"

    async def do_split(goal, link, parts, tracker, events, who, failed_task=None):
        split.append(failed_task)
        return ["jira:ABC-2", "jira:ABC-3"]

    monkeypatch.setattr(auto_split.store, "links", lambda conn, goal_id: [LINK])
    monkeypatch.setattr(auto_split.remedy_permission, "_permit", lambda *_: None)
    monkeypatch.setattr(auto_split.db, "session", lambda *_, **kw: __import__("contextlib").nullcontext(None))
    monkeypatch.setattr(auto_split.ledger, "write", recorded.append)
    monkeypatch.setattr(auto_split.splits, "draft", draft)
    monkeypatch.setattr(auto_split, "split_issue", do_split)
    monkeypatch.setattr(auto_split, "goal_tracker", lambda tracker, goal: Tracker())

    done = asyncio.run(auto_split.run({"id": "g-1", "status": "active"}, None, Events(), Tasks()))

    assert done == ["jira:ABC-1"] and split == ["t-1"]
    assert recorded[0]["situation"] == "failed_too_large"
    facts = _facts(TASK)
    assert facts["split_left"] is True
    decision = decide(Facts("failed", goal="active", failure="permanent", **facts))
    assert (decision.owner, decision.situation) == ("planner", "failed_too_large")


@pytest.mark.parametrize(
    "change",
    [
        {"over": False},
        {"tried": 1},
    ],
)
def test_a_task_the_function_rejects_is_the_operators_to_retry(world, change):
    world.update(change)

    facts = _facts(TASK)

    assert facts["split_left"] is False
    decision = decide(Facts("failed", goal="active", failure="permanent", **facts))
    assert decision.owner == "operator" and "retry" in decision.moves


def test_a_task_with_a_pull_request_or_another_failure_is_not_too_large(world):
    assert not too_large.too_large({**TASK, "pr_url": "https://github.com/o/r/pull/1"}, None)
    assert not too_large.too_large({**TASK, "status_reason": "ended ERROR (spend_limit)"}, None)
    assert too_large.too_large({**TASK, "complexity": "high"}, None)


def test_the_size_test_holds_whatever_muxxys_tries_and_its_own_split_adds_them(world):
    world["tried"] = 1

    assert too_large.larger_than_a_run(TASK, None), "a person's Split still takes it"
    assert not too_large.too_large(TASK, None), "Muxxy's own tries are used"
    assert not too_large.larger_than_a_run({**TASK, "pr_url": "https://github.com/o/r/pull/1"}, None)
    assert not too_large.larger_than_a_run({**TASK, "status_reason": "ended ERROR (spend_limit)"}, None)
    world["over"] = False
    assert not too_large.larger_than_a_run(TASK, None), "a task that fits one run is retried, not split"
