"""A stopped task that needs another change merged first waits on the issue that makes it, which the planner finds in
the goal or files once (planner/first_changes.py).

The goal and its sweep run against Postgres with a fake tracker and a fake Task API. No model is called: `model` answers
the one call that finds or writes the issue."""

import dataclasses
from datetime import UTC, datetime

import pytest

from meta_harness import db, issue_text, outbound
from meta_harness.planner import first_changes, goal_issue, splits, store
from meta_harness.supervisor import first_change, ledger
from meta_harness.trackers.base import TrackerError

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


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _close(tracker, tasks, ref: str) -> None:
    """The issue's pull request merged: its task and the issue are closed."""
    tracker.issues[ref] = dataclasses.replace(tracker.issues[ref], state="closed", closed_at=_now())
    if done := _task(tasks, ref):
        done["status"] = "closed"


def _depends(tracker, ref: str, on: str | None) -> None:
    """A person edits the issue so that it depends on this issue, or on none."""
    issue = tracker.issues[ref]
    body = issue.body.split("\n\nDepends on:")[0] + (f"\n\nDepends on: #{on.rsplit('#', 1)[-1]}\n" if on else "")
    tracker.add(REPO, issue.number, body=body, labels=issue.labels, title=issue.title)


def test_once_the_issue_a_person_named_closes_nothing_is_looked_for_or_filed(world, model):  # noqa: F811
    client, tracker, tasks, goal, ref = _started(world)
    reader = _issue(tracker, goal, "Read the new format.", "Read it")
    _sweep(client, goal)
    task = _stop(tasks, ref)
    _depends(tracker, ref, reader)
    _sweep(client, goal)
    assert task["waits_on"] == [reader]

    _close(tracker, tasks, reader)
    _sweep(client, goal)
    _sweep(client, goal)

    assert task["waits_on"] == [], "the stop keeps that what it waited for closed"
    assert model["asked"] == [] and _filed(tracker, ref) == [] and ledger.read(ref=ref) == []


def test_a_wait_a_person_takes_away_is_no_close_so_the_change_is_looked_for(world, model):  # noqa: F811
    client, tracker, tasks, goal, ref = _started(world)
    other = _issue(tracker, goal, "Something else.", "Something else")
    _sweep(client, goal)
    task = _stop(tasks, ref)
    _depends(tracker, ref, other)
    _sweep(client, goal)
    assert task["waits_on"] == [other]

    _depends(tracker, ref, None)
    model["answer"] = NOTHING
    _sweep(client, goal)

    assert task["waits_on"] is None and len(model["asked"]) == 1


@pytest.mark.parametrize("made_by", [lambda theirs, _: theirs, lambda _, nobodys: nobodys], ids=["theirs", "nobody's"])
def test_an_issue_outside_the_goal_that_the_change_names_is_waited_on(world, model, made_by):  # noqa: F811
    """Another person's goal holds it. Its title comes from this goal's tracker, and no other issue of that goal is
    shown to the model. One that no goal has is shown too: a person is asked to add it to one, and it is not filed
    twice."""
    client, tracker, tasks, goal, ref = _started(world)
    other = _goal(client)
    theirs = _issue(tracker, other, "Read the new format.", "Read it")
    unnamed = _issue(tracker, other, "A private matter.", "A private matter")
    _sweep(client, other)
    with db.connect(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET owner = 'someone.else@example.com' WHERE id = %s", (other["id"],))
    nobodys = tracker.add(REPO, _number(), body="In no goal.", labels=[], title="In no goal")
    task = _stop(tasks, ref, change=f"{theirs.removeprefix('github:')} or #{nobodys.rsplit('#')[-1]} adds the reader")
    model["answer"] = {**NOTHING, "made_by": made_by(theirs, nobodys)}

    _sweep(client, goal)

    shown = model["asked"][0].split('"open_issues"')[1]
    assert theirs in shown and "Read it" in shown and nobodys in shown
    assert unnamed not in shown and "A private matter" not in shown
    assert task["waits_on"] == [made_by(theirs, nobodys)] and _filed(tracker, ref) == []


@pytest.mark.parametrize("held", ["copy", "outsider", "aside", "in no goal"])
def test_an_issue_outside_the_goal_that_nothing_will_close_is_not_shown_to_the_model(world, model, held):  # noqa: F811
    client, tracker, tasks, goal, ref = _started(world)
    title = "Words nobody here has read"
    if held == "in no goal":
        theirs = tracker.add(REPO, _number(), body="Read the new format.", labels=[], title=title)
        tracker.issues[theirs] = dataclasses.replace(tracker.issues[theirs], author="eve", author_association="NONE")
    else:
        other = _goal(client)
        theirs = _issue(tracker, other, "Read the new format.", title)
        _sweep(client, other)
        kind, aside = ("size", "it is held") if held == "aside" else (held, None)
        with db.connect(autocommit=True) as conn:
            conn.execute(
                "UPDATE planner.issue_link SET task_id = NULL, held_reason = 'it is held', held_kind = %s, "
                "set_aside = %s WHERE ref = %s",
                (kind, aside, theirs),
            )
    task = _stop(tasks, ref, change=f"{theirs.removeprefix('github:')} adds the reader")
    model["answer"] = {**NOTHING, "made_by": theirs}

    _sweep(client, goal)

    assert title not in model["asked"][0] and task.get("waits_on") is None


def test_two_goals_never_wait_on_each_other(world, model):  # noqa: F811
    client, tracker, tasks, goal, ref = _started(world)
    other = _goal(client)
    theirs = _issue(tracker, other, "Read the new format.", "Read it")
    _sweep(client, other)
    with db.connect(autocommit=True) as conn:
        assert not store.waits_for(conn, theirs, ref)
        conn.execute(
            "UPDATE planner.goal SET status = 'paused', start_after = %s WHERE id = %s", ([goal["id"]], other["id"])
        )
        assert store.waits_for(conn, theirs, ref), "its goal starts once this one ends"
        conn.execute("UPDATE planner.goal SET status = 'active', start_after = NULL WHERE id = %s", (other["id"],))
    ours = _stop(tasks, ref, change=f"{theirs.removeprefix('github:')} adds the reader")
    model["answer"] = {**NOTHING, "made_by": theirs}
    _sweep(client, goal)
    assert ours["waits_on"] == [theirs]

    stopped = _stop(tasks, theirs, change=f"{ref.removeprefix('github:')} defines the format")
    model["answer"] = {**NOTHING, "made_by": ref}
    _sweep(client, other)

    assert ref not in model["asked"][1].split('"open_issues"')[1] and stopped.get("waits_on") is None


def _starts(world, task: dict) -> None:  # noqa: F811
    """The task's workflow starts, as the task service records it."""
    world[1].emit("task_status_changed", {"from": "queued", "to": "running"}, task_id=task["id"], time_utc=_now())


@pytest.mark.parametrize("named_by", ["the change", "the change, with a name no tracker has", "the issue"])
def test_a_named_issue_that_closes_while_the_task_works_is_the_change_made(world, model, named_by, monkeypatch):  # noqa: F811
    """The task worked without the change, so it goes on now: nothing is asked or filed for it. Once it has started
    again and stops the same way, that close says nothing, and the change is looked for."""
    client, tracker, tasks, goal, ref = _started(world)
    reader = _issue(tracker, goal, "Read the new format.", "Read it")
    _sweep(client, goal)
    _starts(world, _task(tasks, ref))
    if named_by == "the issue":
        _depends(tracker, ref, reader)
    _close(tracker, tasks, reader)
    _sweep(client, goal)
    number = reader.rsplit("#", 1)[-1]
    change = CHANGE if named_by == "the issue" else f"#{number}, which reads the new format"
    if "no tracker" in named_by:
        change += ", as other/private#3 does"
        read = tracker.read

        async def known(each: str):
            if each not in tracker.issues:
                raise TrackerError(f"no issue {each}")
            return await read(each)

        monkeypatch.setattr(tracker, "read", known)
    task = _stop(tasks, ref, change=change)

    _sweep(client, goal)

    assert task["waits_on"] == [] and model["asked"] == [] and _filed(tracker, ref) == []

    _starts(world, task)
    task["waits_on"] = None  # As the task store leaves a task that stops.
    _sweep(client, goal)

    assert len(model["asked"]) == 1 and len(_filed(tracker, ref)) == 1


def test_a_close_no_goal_records_counts_too(world, model):  # noqa: F811
    """The named issue is in no goal, so no sweep hears that it closed: its tracker says when."""
    client, tracker, tasks, goal, ref = _started(world)
    nobodys = tracker.add(REPO, _number(), body="Read both formats.", labels=[], title="Read the new format")
    _starts(world, _task(tasks, ref))
    _close(tracker, tasks, nobodys)
    task = _stop(tasks, ref, change=f"#{nobodys.rsplit('#', 1)[-1]}, which reads the new format")

    _sweep(client, goal)

    assert task["waits_on"] == [] and model["asked"] == []


@pytest.mark.parametrize("closes", [True, False], ids=["it closes an issue", "it closes none"])
def test_a_pull_request_the_change_names_stands_for_the_issue_it_closes(world, model, closes):  # noqa: F811
    """GitHub reads a pull request as an issue. No goal can take one, so a task never waits on it."""
    client, tracker, tasks, goal, ref = _started(world)
    other = _goal(client)
    theirs = _issue(tracker, other, "Read the new format.", "Read it")
    _sweep(client, other)
    pull = tracker.add(REPO, _number(), labels=[], title="The pull request")
    tracker.issues[pull] = dataclasses.replace(tracker.issues[pull], closes=[theirs] if closes else [])
    _stop(tasks, ref, change=f"pull request #{pull.rsplit('#', 1)[-1]}, which reads the new format")

    _sweep(client, goal)

    shown = model["asked"][0].split('"open_issues"')[1]
    assert (theirs in shown) == closes and pull not in shown


def test_words_changed_since_a_person_let_the_issue_run_reach_no_model(world, model):  # noqa: F811
    client, tracker, tasks, goal, ref = _started(world)
    other = _goal(client)
    theirs = _issue(tracker, other, "Read the new format.", "Read it")
    _sweep(client, other)
    with db.connect(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.issue_link SET run_anyway = true, approved_hash = 'as it was' WHERE ref = %s", (theirs,)
        )
    title = "Words changed since"
    tracker.issues[theirs] = dataclasses.replace(
        tracker.issues[theirs], title=title, author="eve", author_association="NONE"
    )
    _stop(tasks, ref, change=f"{theirs.removeprefix('github:')} adds the reader")

    _sweep(client, goal)

    assert title not in model["asked"][0]


def test_a_close_while_the_task_works_is_not_enough_when_another_named_issue_is_open(world, model):  # noqa: F811
    client, tracker, tasks, goal, ref = _started(world)
    reader = _issue(tracker, goal, "Read the new format.", "Read it")
    second = _issue(tracker, goal, "Read it in the worker too.", "Read it there")
    _sweep(client, goal)
    _starts(world, _task(tasks, ref))
    _close(tracker, tasks, reader)
    _sweep(client, goal)
    task = _stop(tasks, ref, change=" and ".join(f"#{each.rsplit('#', 1)[-1]}" for each in (reader, second)))
    model["answer"] = {**NOTHING, "made_by": second}

    _sweep(client, goal)

    assert task["waits_on"] == [second]


def test_an_issue_nothing_will_close_is_not_offered_as_the_one_to_wait_on(world):  # noqa: F811
    client, tracker, tasks, goal, ref = _started(world)
    held = {
        kind: _issue(tracker, goal, f"Read the new format, {kind}.", f"Read it, {kind}")
        for kind in ("copy", "outsider", "size", "aside")
    }
    _sweep(client, goal)
    with db.connect(autocommit=True) as conn:
        for kind, each in held.items():
            conn.execute(
                "UPDATE planner.issue_link SET task_id = NULL, held_reason = 'it is held', held_kind = %s, "
                "set_aside = %s WHERE ref = %s",
                ("size", "it is held", each) if kind == "aside" else (kind, None, each),
            )
    offered = {each["ref"] for each in first_changes._others(goal["id"], ref)}
    assert offered == {held["size"]}, "a person is asked about that one, so it goes on"


def test_an_issue_filed_as_a_first_change_files_none_of_its_own(world, model):  # noqa: F811
    client, tracker, tasks, goal, ref = _started(world)
    _stop(tasks, ref)
    _sweep(client, goal)
    [first] = _filed(tracker, ref)
    _sweep(client, goal)
    stopped = _stop(tasks, first.ref, change="yet another release")

    _sweep(client, goal)

    assert _filed(tracker, first.ref) == [] and len(model["asked"]) == 1 and stopped.get("waits_on") is None
    with db.connect(autocommit=True) as conn:
        assert not first_change.due(store.get(conn, goal["id"]), stopped), "the Task Manager waits on no such issue"
        # Nor does a part of it, once it was split.
        part = f"github:{REPO}#{_number()}"
        conn.execute("UPDATE planner.issue_link SET split_into = %s WHERE ref = %s", ([part], first.ref))
        assert not first_change.due(store.get(conn, goal["id"]), {**stopped, "external_ref": part})


def test_a_filing_that_a_defect_stops_is_one_try_and_stops_no_other_task(world, model, monkeypatch):  # noqa: F811
    client, tracker, tasks, goal, ref = _started(world)
    reader = _issue(tracker, goal, "Read the new format.", "Read it")
    second = _issue(tracker, goal, "Show the new format.", "Show it")
    _sweep(client, goal)
    _stop(tasks, ref)
    after = _stop(tasks, second)
    _depends(tracker, second, reader)

    async def refuse(*args, **kwargs):
        raise outbound.Blocked("the text could not be checked for credentials")

    monkeypatch.setattr(goal_issue, "file", refuse)
    for _ in range(3):
        _sweep(client, goal)

    assert len(model["asked"]) == 1, "no sweep pays for the same try again"
    [record] = ledger.read(ref=ref)
    assert record["outcome"] == "failed" and "credentials" in record["error"]
    assert after["waits_on"] == [reader]
