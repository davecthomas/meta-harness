"""What Muxxy changes on an issue a goal holds is kept on the issue's link as Muxxy's own (planner/own_edits.py).

A person who edits a stopped task's issue, or moves it, asks for the task to run again. A change of Muxxy's own that
nobody kept would be taken for a person's and start the task, and a person's that was kept as Muxxy's would be missed.
"""

import ast
import dataclasses
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from meta_harness import db, migrations, outbound
from meta_harness.planner import copies, own_edits, splits, store
from meta_harness.tasks import store as task_store
from meta_harness.trackers import github, jira
from meta_harness.trackers.base import DONE, TODO, Moved, TrackerError, with_section

from .test_planner import FakeTracker, _label, _number

SRC = Path(__file__).resolve().parents[2] / "src" / "meta_harness"
REPO = "o/r"
BODY = "The cap is not kept.\n\n## Checks\n\n- [ ] `make test` passes\n- [ ] the cap is kept\n"


class Tracker(FakeTracker):
    """A tracker whose issues Muxxy edits and moves, and which counts how often each is read."""

    def __init__(self) -> None:
        super().__init__()
        self.reads = 0
        # The read, counted from 1, that fails, and whether the next edit does.
        self.fails_at = 0
        self.refuses = False
        # What a person does as soon as the tracker has taken an edit of Muxxy's.
        self.then: Callable[[], None] = lambda: None
        # The status each issue is in, by Muxxy's name for it, what the tracker calls each, and how the next move fails:
        # before the tracker made it, or once it had.
        self.at: dict[str, str] = {}
        self.names = {TODO: "To Do", DONE: "Done"}
        self.refuses_move: TrackerError | None = None
        self.loses_answer = False

    async def read(self, ref: str) -> Any:
        self.reads += 1
        if self.reads == self.fails_at:
            raise TrackerError(f"{ref} could not be read", retryable=True, status=503)
        return await super().read(ref)

    async def add_section(self, ref: str, heading: str, text: str) -> None:
        if self.refuses:
            raise TrackerError(f"{ref} could not be written", retryable=False, status=403)
        await super().add_section(ref, heading, text)
        self.then()

    async def rewrite(self, ref: str, title: str, body: str) -> None:
        if self.refuses:
            raise TrackerError(f"{ref} could not be written", retryable=False, status=403)
        # As Jira does, it gives the text back in a layout of its own.
        self.issues[ref] = dataclasses.replace(self.issues[ref], title=title, body=f"{body.strip()} \n\n(edited)\n")

    async def set_status(self, ref: str, status: str) -> Moved:
        if self.refuses_move:
            raise self.refuses_move
        moved, self.at[ref] = self.at.get(ref) != status, status
        if self.loses_answer:
            raise TrackerError("the reply was lost", retryable=True)
        return Moved(self.names[status], moved)

    def person_edits(self, ref: str, body: str) -> None:
        self.issues[ref] = dataclasses.replace(self.issues[ref], body=body)


@pytest.fixture
def held(conn: psycopg.Connection) -> Iterator[tuple[Tracker, str]]:
    """An issue that a goal holds and that a task was made from, and its tracker."""
    migrations.apply(conn)
    tracker = Tracker()
    ref = tracker.add(REPO, _number(), body=BODY)
    goal = store.create(conn, "owner", store.NewGoal(statement="Keep the cap.", repos=[REPO], label=_label()))
    task = task_store.NewTask(
        external_ref=ref,
        repo=REPO,
        task_type="bug",
        priority=2,
        title="Fix it",
        description=BODY,
        acceptance_checks=["make test"],
        words=copies.issue_words("Fix it", BODY),
    )
    task_id = task_store.create(conn, "planner", task, internal=True)[0]["id"]
    conn.execute(
        "INSERT INTO planner.issue_link (ref, goal_id, repo, task_id, state, depends_on) "
        "VALUES (%s, %s, %s, %s, 'open', '{}')",
        (ref, goal["id"], REPO, task_id),
    )
    yield tracker, ref


def _kept(ref: str) -> tuple[str | None, str | None]:
    """What the issue's link says Muxxy left it as: its words and its status."""
    with db.connect() as conn:
        return conn.execute("SELECT muxxy_words, moved_to FROM planner.issue_link WHERE ref = %s", (ref,)).fetchone()


def _moves(ref: str) -> tuple[str | None, str | None]:
    """The status Muxxy last moved the issue to, and the one of a move whose end nobody knows."""
    with db.connect() as conn:
        return conn.execute("SELECT moved_to, moving_to FROM planner.issue_link WHERE ref = %s", (ref,)).fetchone()


def _now(tracker: Tracker, ref: str) -> str:
    issue = tracker.issues[ref]
    return copies.issue_words(issue.title, issue.body)


async def _add(tracker: Tracker, ref: str, heading: str = "Paths", source: str = outbound.GENERATED) -> None:
    async with own_edits.edit(tracker, ref, source) as issue:
        await issue.add_section(heading, "docs")


# An edit


@pytest.mark.db
async def test_muxxys_edit_of_the_words_its_task_was_made_from_is_kept_as_its_own(held):
    tracker, ref = held

    await _add(tracker, ref)
    first = _kept(ref)[0]
    await _add(tracker, ref, "Outcome")

    assert first and first != copies.issue_words("Fix it", BODY)
    assert _kept(ref)[0] == _now(tracker, ref) != first, "and so is its next one, which starts from the last"


@pytest.mark.db
async def test_a_check_ticked_as_the_work_goes_on_is_not_a_persons_edit(held):
    tracker, ref = held
    tracker.person_edits(ref, BODY.replace("- [ ] `make", "- [x] `make"))

    await _add(tracker, ref)

    assert _kept(ref)[0] == _now(tracker, ref)


@pytest.mark.db
async def test_muxxys_edit_after_a_persons_does_not_hide_the_persons(held):
    tracker, ref = held
    await _add(tracker, ref)
    before = _kept(ref)[0]
    tracker.person_edits(ref, tracker.issues[ref].body + "\nKeep it for a day too.\n")

    await _add(tracker, ref, "Outcome")

    assert _kept(ref)[0] == before != _now(tracker, ref)


@pytest.mark.db
async def test_words_a_person_wrote_in_the_console_are_that_persons_edit(held):
    tracker, ref = held

    await _add(tracker, ref, source=outbound.PERSON)

    assert _kept(ref)[0] is None and tracker.reads == 0


@pytest.mark.db
async def test_an_issue_no_task_was_made_from_is_edited_with_nothing_read_or_kept(held, conn):
    tracker, ref = held
    conn.execute("UPDATE planner.issue_link SET task_id = NULL WHERE ref = %s", (ref,))
    free = tracker.add(REPO, _number(), body=BODY)

    await _add(tracker, ref)
    await _add(tracker, free)

    assert _kept(ref)[0] is None and tracker.reads == 0
    assert [at for at, _ in tracker.sections] == [ref, free]


@pytest.mark.db
async def test_an_edit_that_failed_part_of_the_way_is_kept_as_far_as_it_got(held):
    tracker, ref = held

    with pytest.raises(TrackerError, match="could not be written"):
        async with own_edits.edit(tracker, ref, outbound.GENERATED) as issue:
            await issue.add_section("Paths", "docs")
            tracker.refuses = True
            await issue.add_section("Outcome", "It is kept.")

    assert _kept(ref)[0] == _now(tracker, ref)


@pytest.mark.db
@pytest.mark.parametrize("when", ["before Muxxy's first write", "between two of them", "after its last"])
async def test_a_persons_edit_made_during_muxxys_is_still_that_persons(held, when):
    """Adding a section with a model's text takes seconds, and a person may save the issue in them."""
    tracker, ref = held

    def person() -> None:
        tracker.then = lambda: None
        tracker.person_edits(ref, tracker.issues[ref].body.replace("not kept", "not kept for a day"))

    async with own_edits.edit(tracker, ref, outbound.GENERATED) as issue:
        if when == "before Muxxy's first write":
            person()
        if when == "between two of them":
            tracker.then = person
        await issue.add_section("Paths", "docs")
        if when == "after its last":
            tracker.then = person
        await issue.add_section("Outcome", "It is kept.")

    assert "for a day" in tracker.issues[ref].body and "It is kept." in tracker.issues[ref].body
    assert _kept(ref)[0] is None


@pytest.mark.db
async def test_an_edit_that_failed_before_it_wrote_anything_keeps_nothing(held):
    """A person may have written the very section that Muxxy was about to add."""
    tracker, ref = held

    with pytest.raises(TrackerError, match="could not be written"):
        async with own_edits.edit(tracker, ref, outbound.GENERATED) as issue:
            tracker.person_edits(ref, with_section(BODY, "Paths", "docs"))
            tracker.refuses = True
            await issue.add_section("Paths", "docs")

    assert _kept(ref)[0] is None


@pytest.mark.db
async def test_an_issue_written_again_is_kept_as_its_tracker_gives_it_back(held):
    tracker, ref = held

    async with own_edits.edit(tracker, ref, outbound.GENERATED) as issue:
        await issue.rewrite("Fix the cap", "Keep it.")

    assert _kept(ref)[0] == _now(tracker, ref) != copies.issue_words("Fix the cap", "Keep it.")


@pytest.mark.db
async def test_an_issue_that_could_not_be_written_again_keeps_nothing(held):
    tracker, ref = held

    with pytest.raises(TrackerError, match="could not be written"):
        async with own_edits.edit(tracker, ref, outbound.GENERATED) as issue:
            tracker.person_edits(ref, "Something else.")
            tracker.refuses = True
            await issue.rewrite("Fix the cap", "Keep it.")

    assert _kept(ref)[0] is None


@pytest.mark.db
@pytest.mark.parametrize("fails_at", [1, 2])
async def test_an_edit_stands_when_the_issue_cannot_be_read_before_or_after_it(held, caplog, fails_at):
    tracker, ref = held
    tracker.fails_at = fails_at

    with caplog.at_level(logging.WARNING):
        await _add(tracker, ref)

    assert "docs" in tracker.issues[ref].body and _kept(ref)[0] is None
    assert any(ref in r.getMessage() for r in caplog.records)


async def test_an_edit_and_a_move_stand_when_the_store_is_down(monkeypatch, caplog):
    def down(*args: Any, **kwargs: Any) -> None:
        raise psycopg.OperationalError("the database cannot be reached")

    monkeypatch.setattr(own_edits.db, "session", down)
    tracker = Tracker()
    ref = tracker.add(REPO, _number(), body=BODY)

    with caplog.at_level(logging.WARNING):
        await _add(tracker, ref)
        assert await own_edits.move(tracker, ref, TODO) == "To Do"

    assert "docs" in tracker.issues[ref].body
    assert len([r for r in caplog.records if ref in r.getMessage()]) == 3, "the edit, and the move's start and end"


# A move


@pytest.mark.db
async def test_a_move_keeps_the_trackers_own_name_for_the_status(held):
    tracker, ref = held

    assert await own_edits.move(tracker, ref, DONE) == "Done"
    assert _moves(ref) == ("Done", None)

    assert await own_edits.move(tracker, ref, TODO) == "To Do"
    assert _moves(ref) == ("To Do", None)

    assert await own_edits.move(tracker, ref, TODO) == ""
    assert _moves(ref) == ("To Do", None), "an issue already there was not moved, so what was kept stands"


@pytest.mark.db
async def test_an_issue_that_a_person_moved_there_first_is_not_muxxys_move(held):
    tracker, ref = held
    tracker.at[ref] = DONE

    assert await own_edits.move(tracker, ref, DONE) == ""

    assert _moves(ref) == (None, None)


@pytest.mark.db
async def test_a_move_whose_answer_was_lost_is_kept_once_its_next_try_finds_the_issue_there(held):
    tracker, ref = held
    tracker.loses_answer = True
    with pytest.raises(TrackerError, match="reply was lost"):
        await own_edits.move(tracker, ref, DONE)
    assert _moves(ref) == (None, DONE), "nobody knows yet whether it moved"
    tracker.loses_answer = False

    assert await own_edits.move(tracker, ref, DONE) == "Done"

    assert _moves(ref) == ("Done", None)


@pytest.mark.db
async def test_a_move_whose_answer_was_lost_says_nothing_of_a_later_move_to_another_status(held):
    tracker, ref = held
    tracker.loses_answer = True
    with pytest.raises(TrackerError):
        await own_edits.move(tracker, ref, DONE)
    tracker.loses_answer, tracker.at[ref] = False, TODO  # A person opened it again.

    assert await own_edits.move(tracker, ref, TODO) == ""

    assert _moves(ref) == (None, None)


@pytest.mark.db
async def test_a_move_the_tracker_refused_leaves_a_later_one_to_the_person_who_makes_it(held):
    tracker, ref = held
    tracker.refuses_move = TrackerError("its workflow has no move to Done", retryable=False)
    with pytest.raises(TrackerError, match="no move to Done"):
        await own_edits.move(tracker, ref, DONE)
    tracker.refuses_move, tracker.at[ref] = None, DONE

    assert await own_edits.move(tracker, ref, DONE) == ""

    assert _moves(ref) == (None, None)


@pytest.mark.db
async def test_the_close_of_an_issue_whose_parts_are_all_done_is_muxxys_move(held):
    tracker, ref = held
    part = f"github:{REPO}#{_number()}"
    links = [
        {"ref": ref, "state": "open", "split_into": [part], "goal_id": "g"},
        {"ref": part, "state": "closed", "split_into": None},
    ]

    assert await splits.close_done(tracker, links) == [ref]

    assert _moves(ref) == ("Done", None)


# The hash of an issue's words


def test_an_issues_words_read_alike_from_each_tracker_and_with_its_checks_ticked():
    said = copies.issue_words("Keep the cap", BODY)

    assert copies.issue_words("Keep the cap", BODY.replace("[ ]", "[x]")) == said
    assert copies.issue_words("Keep the cap", BODY.replace("- [ ] ", "- ")) == said
    assert copies.issue_words("Keep the cap", jira.markdown(jira.wiki(BODY))) == said
    data = {"number": 7, "title": "Keep the cap", "body": BODY.replace("\n", "\r\n"), "state": "open", "labels": []}
    assert copies.issue_words("Keep the cap", github._issue(REPO, data).body) == said

    assert copies.issue_words("Keep the cap", BODY.replace("the cap is kept", "the cap is shown")) != said
    assert copies.issue_words("Keep the limit", BODY) != said
    assert copies.issue_words("Keep the cap", with_section(BODY, "Paths", "docs")) != said


# Every edit and move goes through here.


def _edits(node: ast.AsyncWith) -> set[str]:
    """The names an `async with own_edits.edit(...) as name` gives the edit under way."""
    return {
        item.optional_vars.id
        for item in node.items
        if ast.unparse(item.context_expr).startswith("own_edits.edit(") and isinstance(item.optional_vars, ast.Name)
    }


# What a task's own status is set through: the Task API's client, and the task store under it.
OF_TASKS = {"tasks", "_tasks", "store"}


def _unkept(source: str) -> list[tuple[str, int]]:
    """Each place that changes an issue on a tracker with nothing kept, with its line: a section added or a body written
    again through anything but the edit that `own_edits.edit` gives, and a move through a tracker's own set_status. One
    handed on for another to call is found too, as one called in place is."""
    found: list[tuple[str, int]] = []

    def look(node: ast.AST, edits: frozenset[str]) -> None:
        if isinstance(node, ast.AsyncWith):
            edits |= _edits(node)
        if isinstance(node, ast.Attribute):
            whose = ast.unparse(node.value).removesuffix("()").rsplit(".", 1)[-1]
            if node.attr in ("add_section", "rewrite") and whose not in edits:
                found.append((node.attr, node.lineno))
            if node.attr == "set_status" and whose not in OF_TASKS:
                found.append((node.attr, node.lineno))
        for child in ast.iter_child_nodes(node):
            look(child, edits)

    look(ast.parse(source), frozenset())
    return found


def test_every_edit_and_move_of_an_issue_is_kept_as_muxxys_own() -> None:
    found = [
        f"{path.relative_to(SRC)}:{line} {name}"
        for path in sorted(SRC.rglob("*.py"))
        if path.parent.name != "trackers" and path.name != "own_edits.py"
        for name, line in _unkept(path.read_text())
    ]
    assert not found, f"edit an issue inside own_edits.edit, and move one with own_edits.move: {found}"


def test_the_scan_finds_each_change_that_is_not_kept() -> None:
    planted = """
async def changes(writer, tasks, ref):
    await writer.add_section(ref, "Paths", "docs")
    await writer.rewrite(ref, "A title", "A body")
    await writer.set_status(ref, "todo")
    async with other.edit(writer, ref, "generated"):
        await writer.add_section(ref, "Paths", "docs")
    async with own_edits.edit(writer, ref, "generated") as issue:
        await issue.add_section("Paths", "docs")
        await issue.rewrite("A title", "A body")
        await writer.add_section(ref, "Paths", "docs")
        await writer.set_status(ref, "todo")
    await issue.add_section("Paths", "docs")
    await tell(ref, partial(writer.set_status, ref, "todo"))
    await tell(ref, lambda: writer.set_status(ref, "todo"))
    await own_edits.move(writer, ref, "todo")
    await tell(ref, partial(own_edits.move, writer, ref, "todo"))
    _tasks().set_status(ref, "queued")
    await asyncio.to_thread(self.tasks.set_status, ref, "queued")
"""
    assert _unkept(planted) == [
        ("add_section", 3),
        ("rewrite", 4),
        ("set_status", 5),
        ("add_section", 7),
        ("add_section", 11),
        ("set_status", 12),
        ("add_section", 13),
        ("set_status", 14),
        ("set_status", 15),
    ]
