"""A stopped task that needs another change merged first waits on the issue that makes it, which the planner finds in
the goal or files once (planner/first_changes.py).

The goal and its sweep run against Postgres with a fake tracker and a fake Task API. No model is called: `model` answers
the one call that finds or writes the issue."""

import dataclasses

import pytest

from meta_harness import db, issue_text
from meta_harness.planner import first_changes, splits, store
from meta_harness.supervisor import first_change, ledger

from .test_fix_issue import world  # noqa: F401
from .test_planner import OPERATOR, _number, migrated, registry  # noqa: F401
from .test_sizing import CHECKS, REPO, _goal, _payloads, _sweep, _task

CHANGE = "a release that reads the new format, live before anything writes it"
DRAFT = {
    "made_by": "",
    "title": "Read the new format",
    "what": "Read both formats. Write neither.",
    "outcome": "A row in the new format is read.",
    "paths": ["src/reader.py"],
    "checks": ["pytest tests/test_reader.py"],
}
NOTHING = {"made_by": "", "title": "", "what": "", "outcome": "", "paths": [], "checks": []}


@pytest.fixture
def model(monkeypatch):
    """The model that finds or writes the issue: it answers `answer`, and each question it was asked is kept."""
    state: dict = {"answer": DRAFT, "asked": []}

    async def write(told, given, schema, transport=None, again=""):
        state["asked"].append(str(given))
        if isinstance(state["answer"], Exception):
            raise state["answer"]
        return state["answer"], "test:writer", "0.0100"

    monkeypatch.setattr(splits, "write", write)
    return state


def _issue(tracker, goal: dict, body: str = "Write the new format.", title: str = "Save it") -> str:
    text = f"{body}\n\nPaths: src\n\n{CHECKS}"
    return tracker.add(REPO, _number(), body=text, labels=[goal["label"]], title=title)


def _stop(tasks, ref: str, status: str = "failed", change: str = CHANGE) -> dict:
    """The issue's task stops as a run or a review that needs another change first leaves it."""
    task = _task(tasks, ref)
    assert task is not None
    reason = f"review round 1 needs work that is not on the base branch yet: {change}"
    task.update(
        status=status, status_reason=reason, reason_kind="needs_work", reason_facts={"round": 1, "change": change}
    )
    return task


def _started(world, **fields) -> tuple:  # noqa: F811
    """A goal with one issue whose task was made."""
    client, _, tracker, tasks, _ = world
    goal = _goal(client, **fields)
    ref = _issue(tracker, goal)
    _sweep(client, goal)
    return client, tracker, tasks, goal, ref


def _filed(tracker, ref: str) -> list:
    return [issue for issue in getattr(tracker, "created", []) if first_changes.origin(ref) in issue.body]


@pytest.mark.parametrize("status", ["failed", "review_unresolved"])
def test_the_change_no_issue_makes_is_filed_once_and_the_task_waits_on_it(world, model, status):  # noqa: F811
    client, tracker, tasks, goal, ref = _started(world)
    task = _stop(tasks, ref, status)

    _sweep(client, goal)

    [issue] = _filed(tracker, ref)
    assert issue.title == DRAFT["title"] and DRAFT["what"] in issue.body
    assert issue_text.issue_paths(issue.body) == ["src/reader.py"]
    assert issue_text.acceptance_checks(issue.body) == ["pytest tests/test_reader.py"]
    assert not splits.is_part(issue.body), "the task's own issue still runs, after it"
    assert CHANGE in model["asked"][0]
    assert task["waits_on"] == [issue.ref]
    [record] = ledger.read(ref=ref)
    assert (record["remedy"], record["outcome"], record["task_id"]) == ("first_change", "done", task["id"])
    assert CHANGE in record["because"] and splits.short(issue.ref) in record["did"]
    assert _payloads(world[1], "split_drafted")[-1]["usd_cost"] == "0.0100", "what it cost is the goal's spend"

    # The goal works on it, and no later sweep asks the model or files again.
    _sweep(client, goal)
    assert _task(tasks, issue.ref) is not None
    assert len(model["asked"]) == 1 and len(_filed(tracker, ref)) == 1 and task["waits_on"] == [issue.ref]

    # It closes: the task waits on nothing, and the same stop files nothing more.
    tracker.issues[issue.ref] = dataclasses.replace(tracker.issues[issue.ref], state="closed")
    _sweep(client, goal)
    _sweep(client, goal)
    assert task["waits_on"] == [] and len(model["asked"]) == 1


def test_an_open_issue_of_the_goal_that_makes_the_change_is_the_one_it_waits_on(world, model):  # noqa: F811
    client, tracker, tasks, goal, ref = _started(world)
    reader = _issue(tracker, goal, "Read the new format.", "Read it")
    after = _issue(tracker, goal, f"Show it.\n\nDepends on: #{ref.rsplit('#', 1)[-1]}", "Show it")
    _sweep(client, goal)
    task = _stop(tasks, ref)
    model["answer"] = {**NOTHING, "made_by": reader}

    _sweep(client, goal)

    assert task["waits_on"] == [reader] and _filed(tracker, ref) == []
    asked = model["asked"][0]
    assert reader in asked and after not in asked, "an issue that waits on this one cannot come before it"


def test_a_depends_on_line_a_person_writes_is_the_wait_and_no_model_is_asked(world, model):  # noqa: F811
    client, tracker, tasks, goal, ref = _started(world)
    reader = _issue(tracker, goal, "Read the new format.", "Read it")
    task = _stop(tasks, ref)
    issue = tracker.issues[ref]
    body = f"{issue.body}\n\nDepends on: #{reader.rsplit('#', 1)[-1]}\n"
    tracker.add(REPO, issue.number, body=body, labels=issue.labels, title=issue.title)

    _sweep(client, goal)

    assert task["waits_on"] == [reader] and model["asked"] == []


@pytest.mark.parametrize(
    "answer",
    [splits.SplitError("the model did not finish (length).", "Try again"), NOTHING, {**NOTHING, "made_by": "o/r#1"}],
    ids=["the model failed", "no code makes it", "an issue it was not shown"],
)
def test_a_try_that_fails_is_recorded_and_not_made_again(world, model, answer):  # noqa: F811
    client, tracker, tasks, goal, ref = _started(world)
    task = _stop(tasks, ref)
    model["answer"] = answer

    _sweep(client, goal)
    _sweep(client, goal)

    assert len(model["asked"]) == 1 and _filed(tracker, ref) == [] and not task.get("waits_on")
    [record] = ledger.read(ref=ref)
    assert (record["remedy"], record["outcome"]) == ("first_change", "failed") and record["error"]


def test_nothing_is_looked_for_when_the_goal_asks_first_or_the_setting_is_off(world, model, monkeypatch):  # noqa: F811
    client, tracker, tasks, goal, ref = _started(world)
    task = _stop(tasks, ref)
    with db.connect(autocommit=True) as conn:
        active = store.get(conn, goal["id"])
    assert first_change.due(active, task)
    assert not first_change.due({**active, "autonomy": "ask"}, task)
    assert not first_change.due({**active, "status": "paused"}, task)
    assert not first_change.due(active, {**task, "kind": "pull_request"}), "a person's own pull request"
    assert not first_change.due(
        active, {**task, "reason_kind": "nothing_changed", "status_reason": "it changed nothing"}
    )
    monkeypatch.setattr(first_change.routing, "task_policy", lambda: {"remedies": {"first_change": 0}})
    assert not first_change.due(active, task)
    _sweep(client, goal)
    assert model["asked"] == []
