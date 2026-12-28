"""A spec goal's document is fixed in a pull request as its review asks, then reviewed again (planner/document_improve.py,
planner/document_review.py, planner/goal_types.py). These tests need Postgres, and no test reaches GitHub: each
call the stage makes to the code host is a method replaced on code_hosts.GitHub."""

import asyncio
import base64
import dataclasses
import logging
from datetime import UTC, datetime
from typing import Any

import pytest

from meta_harness import code_hosts, db, outbound, prompts, remote, said
from meta_harness.code_hosts import CodeHostError, PullRequest
from meta_harness.config import store as config_store
from meta_harness.planner import (
    document_fix,
    document_improve,
    document_lives,
    document_review,
    goal_types,
    membership,
    review_run,
    specs,
    stages,
    store,
    sweep,
    tracker_progress,
    wakes,
)
from meta_harness.run_service.shared import ALREADY_DONE_REASON, NEEDS_PERSON_REASON
from meta_harness.stop_steps import checked
from meta_harness.tasks import kinds
from meta_harness.tasks.client import StartRefused
from meta_harness.trackers.base import DONE, IN_REVIEW, TrackerError

from . import document_reviews
from .document_reviews import ASKS, BLOCKS, SPEC
from .document_reviews import goal as _goal
from .document_reviews import needs as _needs
from .document_reviews import read as _read
from .document_reviews import reviews as _reviews
from .test_planner import OPERATOR, REPO, migrated, registry  # noqa: F401
from .test_planning import world  # noqa: F401

pytestmark = pytest.mark.db


@pytest.fixture
def yolo_offered(monkeypatch):
    """The deployment offers YOLO, as a sysadmin allows it under Task policy."""
    current = config_store.current_document
    monkeypatch.setattr(
        config_store,
        "current_document",
        lambda kind: (
            {**current(kind), "autonomy_modes": ["standard", "full", "yolo"]}
            if kind == "task_policy"
            else current(kind)
        ),
    )


FIXED = SPEC + "\nOnly the data's owner may export it.\n"
PR = f"https://github.com/{REPO}/pull/7"
# A blocking question that is not about scope, beside the blocking fix: on a YOLO goal its fix answers it.
WITH_QUESTION = {
    **BLOCKS,
    "findings": [
        BLOCKS["findings"][0],
        {
            "path": "exports.md",
            "line": 1,
            "blocking": True,
            "body": "[quality] Name the format. Question: CSV or JSON?",
        },
    ],
}


@pytest.fixture
def host(monkeypatch) -> dict:
    """The code host as the stage meets it: no file at a new file's path, comments kept, and each pull request in the
    state the test sets (`pulls`, by number), open until then."""
    kept: dict = {"comments": [], "pulls": {}, "files": {}}

    async def file(self, repo, path, ref=""):
        if path in kept["files"]:
            text = kept["files"][path]
            return {"type": "file", "encoding": "base64", "content": base64.b64encode(text.encode()).decode()}
        raise CodeHostError(f"no {path} in {repo}", retryable=False, status=404)

    async def head_commit(self, repo, branch=""):
        return {"sha": "abc123"}

    async def comment(self, repo, number, body, provenance=None):
        kept["comments"].append((repo, number, str(body)))
        return f"https://github.com/{repo}/pull/{number}#c1"

    async def read_pull_request(self, repo, number):
        state = kept["pulls"].get(number, "open")
        return PullRequest(
            repo, number, f"https://github.com/{repo}/pull/{number}", state, "h", "m" if state == "merged" else ""
        )

    monkeypatch.setattr(code_hosts.GitHub, "file", file)
    monkeypatch.setattr(code_hosts.GitHub, "head_commit", head_commit)
    monkeypatch.setattr(code_hosts.GitHub, "comment", comment)
    monkeypatch.setattr(code_hosts.GitHub, "read_pull_request", read_pull_request)
    return kept


def _in_a_file(goal: dict, host: dict, text: str = SPEC) -> None:
    """The goal's document is a file in its repo, docs/exports.md, holding text."""
    host["files"]["docs/exports.md"] = text
    with db.session(autocommit=True) as conn:
        specs.save(conn, goal["id"], "docs/exports.md", text, "dave", specs.Lives(specs.FILE, REPO, "docs/exports.md"))


def _fix_task(tasks, goal: dict) -> dict:
    """The task of the goal's newest fix."""
    return tasks.tasks[document_fix.newest(goal["id"]).task_id]


# The Task Manager's record of a failed task it asks a person about: nothing moves it on without one.
ASKED = {"owner": "operator", "situation": "failed", "reason": "its run failed", "ask": "Retry it"}
# Its record of a failed task it retries itself.
RETRIES = {"owner": "supervisor", "situation": "retry", "reason": "it may be retried", "ask": ""}


def _untold(goal: dict, tracker, tasks) -> bool:
    """Whether the fix issue's tracker is owed what its task says now (tracker_progress.owed): the goal's next watch
    tells it."""
    fix = document_fix.newest(goal["id"])
    with db.session(autocommit=True) as conn:
        link = store.link(conn, fix.ref)
    return tracker_progress.owed(tracker, link, tasks.get(fix.task_id)) is not None


def _progress(goal: dict) -> str | None:
    """What the fix issue's tracker was last told of its task (its link's `progress`)."""
    with db.session(autocommit=True) as conn:
        return store.link(conn, document_fix.newest(goal["id"]).ref)["progress"]


def _failed(fix: dict, standing: dict = ASKED) -> None:
    """The fix's task failed, and the Task Manager recorded who has it."""
    fix.update(status="failed", status_reason="the run stopped", standing=dict(standing))


def _merged(client, tasks, host: dict, goal: dict, text: str = FIXED) -> dict:
    """The fix's pull request merges with text in the document's file, and the planner's pass reads it."""
    fix = _fix_task(tasks, goal)
    fix.update(pr_url=PR, status="ready")
    host["pulls"][7] = "merged"
    host["files"]["docs/exports.md"] = text
    document_reviews.turn(client)
    return _read(client, goal)


def test_stop_after_improve_files_one_fix_issue_whose_task_edits_only_the_document(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, stop="improve")
    _in_a_file(goal, host)

    improving = document_reviews.ends(client, events, tasks, goal, BLOCKS)

    assert (improving["status"], improving["stage"], improving["stop"]) == ("reviewing", "improve", "improve")
    assert improving["awaited"]["tasks"]["kind"] == "goal_improve_awaited"
    [issue] = tracker.created
    assert issue.title == "Improve docs/exports.md as its review asks"
    assert "## Acceptance checks" in issue.body and "\n\nPaths: docs/exports.md\n" in issue.body
    assert "review 1 of the document, findings d1-1, d1-2" in issue.body
    fix = _fix_task(tasks, goal)
    assert (fix["external_ref"], fix["repo"], fix["paths"]) == (issue.ref, REPO, ["docs/exports.md"])
    assert fix["description"].startswith(document_improve.skill_text()), "the skill, never the issue"
    assert "Fix: Only the data's owner may export it." in fix["description"]
    assert "Question: CSV?" in fix["description"] and "answer no question" in fix["description"]
    assert issue.body not in fix["description"]
    [row] = document_fix.rows(goal["id"])
    assert (row.state, row.ref, row.task_id, row.seed) == ("running", issue.ref, fix["id"], None)
    assert improving["document_fix"]["task_id"] == fix["id"], "the scheduler reads the running fix from the goal"
    link = next(i for i in improving["issues"] if i["ref"] == issue.ref)
    assert link["task_id"] == fix["id"], "the fix issue gets an ordinary card on the goal's board"
    for status, pr, column in (("queued", "", "queued"), ("running", "", "running"), ("ready", PR, "attention")):
        fix.update(status=status, pr_url=pr)
        board = client.get(f"/v1/goals/{goal['id']}/issues", headers=OPERATOR).json()["issues"]
        [card] = [i for i in board if i["ref"] == issue.ref]
        assert card["column"] == column, "its card moves through the Board's columns as any issue's"

    document_reviews.turn(client)
    document_reviews.turn(client)
    assert len(tracker.created) == 1 and len(document_fix.rows(goal["id"])) == 1, "one fix issue for one review"
    assert (
        "document_fix_filed",
        {"goal_id": goal["id"], "round": 1, "version": row.version, "ref": issue.ref, "task_id": fix["id"]},
    ) in events.events


def test_the_merged_fix_gets_a_new_review_and_the_goal_ends_improved(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, stop="improve")
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)

    reviewing = _merged(client, tasks, host, goal)

    assert (reviewing["status"], reviewing["stage"]) == ("reviewing", "review")
    assert document_fix.rows(goal["id"])[0].state == "landed"
    assert specs.of(goal["id"])["text"] == FIXED, "the document is read again where it lives"
    assert len(_reviews(tasks, goal)) == 2, "the new version gets its review"
    assert review_run.current(document_review.DOCUMENT, goal["id"])["state"] == "running"
    [(_, number, body)] = host["comments"]
    assert number == 7 and "- d1-2, line 1: CSV?" in body, "the advice's question is left for the author"

    ended = document_reviews.ends(
        client, events, tasks, goal, {**document_reviews.CLEAN, "previous": [{"id": "d1-1", "fixed": True}]}
    )

    assert (ended["status"], ended["stage"], ended["ending"], ended["ending_said"]) == (
        "paused",
        "improve",
        "improved",
        "Improved: ready to build",
    )
    assert ended["moves"] == ["plan_document", "plan_build_document", "cancel", "change", "follow_up"], (
        "a button for each later stop"
    )
    assert [n["action"] for n in _needs(client, goal)] == ["plan_document"]
    assert len(tracker.created) == 1, "a review that passed after a fix landed files no second fix"


def test_a_merged_fix_issue_its_tracker_keeps_open_is_told_and_never_planned(world, host, monkeypatch):  # noqa: F811
    # On Jira and Muxxy's own tracker, a merge closes an issue only once the tracker is told; this one stays open.
    client, events, tracker, tasks = world
    told: list[tuple[str, str]] = []

    async def set_status(self, ref, status):
        told.append((ref, status))
        return status

    async def link_pull_request(self, ref, url, title):
        told.append((ref, url))

    monkeypatch.setattr(type(tracker), "writes_progress", True, raising=False)
    monkeypatch.setattr(type(tracker), "set_status", set_status, raising=False)
    monkeypatch.setattr(type(tracker), "link_pull_request", link_pull_request, raising=False)
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    ref = document_fix.newest(goal["id"]).ref

    _merged(client, tasks, host, goal)

    assert (ref, PR) in told and (ref, DONE) in told, "the tracker is told of the pull request, then of the merge"
    assert tracker.issues[ref].state == "open"
    planning = document_reviews.ends(
        client, events, tasks, goal, {**document_reviews.CLEAN, "previous": [{"id": "d1-1", "fixed": True}]}
    )
    assert planning["status"] == "planning"
    assert f"## {ref}" not in tasks.tasks[planning["plan_task_id"]]["description"], "no plan plans over the fix"


@pytest.fixture
def told(world, monkeypatch) -> dict:  # noqa: F811
    """The goal's tracker is told each issue's progress, as Jira is (tracker_progress.write). Returns what it was told,
    (ref, status or pull request), and `fails`: while it holds an error, telling the tracker a status raises it."""
    kept: dict = {"told": [], "fails": None}
    tracker = world[2]

    async def set_status(self, ref, status):
        if kept["fails"] is not None:
            raise kept["fails"]
        kept["told"].append((ref, status))
        return status

    async def link_pull_request(self, ref, url, title):
        kept["told"].append((ref, url))

    monkeypatch.setattr(type(tracker), "writes_progress", True, raising=False)
    monkeypatch.setattr(type(tracker), "set_status", set_status, raising=False)
    monkeypatch.setattr(type(tracker), "link_pull_request", link_pull_request, raising=False)
    return kept


def test_a_fix_task_ready_after_its_pull_request_opened_is_told_in_review(world, host, told):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    ref = document_fix.newest(goal["id"]).ref
    fix = _fix_task(tasks, goal)
    fix.update(pr_url=PR, status="running")
    document_reviews.turn(client)
    document_reviews.turn(client)
    assert (ref, PR) in told["told"] and (ref, IN_REVIEW) not in told["told"]

    fix["status"] = "ready"
    document_reviews.turn(client)

    assert (ref, IN_REVIEW) in told["told"], "told at the turn after it changed, with no new pull request"


def test_a_merge_its_tracker_refused_is_told_at_a_later_turn_and_logged_once(world, host, told, caplog, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    ref = document_fix.newest(goal["id"]).ref
    told["fails"] = TrackerError("502 the tracker did not answer", retryable=True, status=502)

    with caplog.at_level(logging.WARNING, logger="meta_harness.planner"):
        _merged(client, tasks, host, goal)
        planning = document_reviews.ends(
            client, events, tasks, goal, {**document_reviews.CLEAN, "previous": [{"id": "d1-1", "fixed": True}]}
        )
        document_reviews.turn(client)

    assert planning["status"] == "planning" and (ref, DONE) not in told["told"]
    said_of = f"goal {goal['id']}: its sweep could not finish"
    failed = [r for r in caplog.records if said_of in r.getMessage() and "502" in r.getMessage()]
    assert len(failed) == 1, "the same failure is logged once"
    told["fails"] = None
    document_reviews.turn(client)
    assert (ref, DONE) in told["told"], "the planning turn tells it"
    assert _progress(goal) == "done"
    assert not _untold(goal, tracker, tasks), "nothing is left to tell"
    written = _writes(monkeypatch, goal)
    document_reviews.turn(client)
    assert written == [], "a planning goal whose watch finished is not watched again"


@pytest.mark.parametrize("watch_raised", [False, True])
def test_a_planning_goal_tells_its_fix_issue_after_the_planner_restarted(world, host, told, monkeypatch, watch_raised):  # noqa: F811
    """What a planning goal's fix issue is owed is read from the database (document_improve.tracker_owed), so neither a
    restart, which empties what the planner kept in memory, nor a watch that raised before it kept anything, leaves
    the issue untold."""
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    ref = document_fix.newest(goal["id"]).ref
    told["fails"] = TrackerError("502 the tracker did not answer", retryable=True, status=502)
    if watch_raised:
        watch = sweep.watch_goal

        async def raises(*args, **kwargs):
            # It records the pull request's end, then raises before anything keeps what it could not tell.
            await watch(*args, **kwargs)
            raise RuntimeError("the watch stopped")

        monkeypatch.setattr(sweep, "watch_goal", raises)
    _merged(client, tasks, host, goal)
    passes = {**document_reviews.CLEAN, "previous": [{"id": "d1-1", "fixed": True}]}
    planning = document_reviews.ends(client, events, tasks, goal, passes)
    assert planning["status"] == "planning" and (ref, DONE) not in told["told"]

    # The planner restarts, as every deploy restarts it: what the process kept in memory is gone.
    client.app.state.sweeps.clear()
    told["fails"] = None
    if watch_raised:
        monkeypatch.setattr(sweep, "watch_goal", watch)
    document_reviews.turn(client)

    assert (ref, DONE) in told["told"], "the planning turn tells the fix issue its pull request merged"


def test_a_watch_error_leaves_the_goals_page_once_the_goal_is_no_longer_watched(world, host, told):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _fix_task(tasks, goal).update(pr_url=PR, status="running")
    told["fails"] = TrackerError("502 the tracker did not answer", retryable=True, status=502)
    document_reviews.turn(client)
    assert (client.app.state.sweeps.get(goal["id"]) or {}).get("errors"), "the watch's failure is on the goal's page"

    canceled = client.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR)
    assert canceled.status_code == 200, canceled.text
    # Its follow-up, and every later pass of the planner: none watches a canceled goal.
    client.app.state.label_watch.swept(goal["id"], [])
    document_reviews.turn(client)

    shown = client.get(f"/v1/goals/{goal['id']}", headers=OPERATOR).json()
    assert not (shown.get("sweep") or {}).get("errors"), (shown.get("sweep") or {}).get("errors")
    failing = client.get("/v1/supervisor", headers=OPERATOR).json()["sweeps_failing"]
    assert goal["id"] not in failing, "GET /v1/supervisor no longer counts it as failing"


@pytest.mark.parametrize("where", ["task_api", "blocked"])
def test_a_failure_while_telling_the_tracker_leaves_the_turn_and_is_tried_again(world, host, told, monkeypatch, where):  # noqa: F811
    from meta_harness.planner import tracker_progress
    from meta_harness.tasks.client import TaskApiError

    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    ref = document_fix.newest(goal["id"]).ref
    failing = {"on": True}
    if where == "task_api":
        listed = type(tasks).list

        def list_tasks(self, statuses=None, goal_id=None, limit=100):
            if failing["on"] and statuses == tracker_progress.TASK_STATUSES:
                raise TaskApiError(502, "the task service did not answer")
            return listed(self, statuses, goal_id, limit)

        monkeypatch.setattr(type(tasks), "list", list_tasks)
    else:
        body = tracker_progress._body

        async def blocked(*args, **kwargs):
            if failing["on"]:
                raise outbound.Blocked("the writing pass stopped it")
            return await body(*args, **kwargs)

        monkeypatch.setattr(tracker_progress, "_body", blocked)

    reviewing = _merged(client, tasks, host, goal)

    assert (reviewing["stage"], len(_reviews(tasks, goal))) == ("review", 2), "the turn went on"
    failing["on"] = False
    assert _untold(goal, tracker, tasks), "the merge is not saved as told"
    document_reviews.turn(client)
    assert (ref, DONE) in told["told"] and not _untold(goal, tracker, tasks)


def _a_day_since_the_merge(goal: dict) -> None:
    """The goal's fix merged a day ago."""
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.document_fix SET landed_at = now() - interval '1 day' WHERE goal_id = %s", (goal["id"],)
        )


def _merged_unread(client, tasks, host: dict, goal: dict) -> None:
    """The fix's pull request merges and its document's file cannot be read after, past the time Muxxy reads it again:
    the first pass reads it once, and the next pass, a day after the merge, reads it again and gives up."""
    _fix_task(tasks, goal).update(pr_url=PR, status="ready")
    host["pulls"][7] = "merged"
    del host["files"]["docs/exports.md"]
    document_reviews.turn(client)
    _a_day_since_the_merge(goal)
    document_reviews.turn(client)


def test_a_document_unread_after_its_fix_merged_goes_back_to_review_and_waits_with_why(world, host, caplog):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)

    with caplog.at_level(logging.WARNING, logger="meta_harness.planner"):
        _merged_unread(client, tasks, host, goal)
        document_reviews.turn(client)

    moved = _read(client, goal)
    assert (moved["status"], moved["stage"]) == ("reviewing", "review")
    [need] = _needs(client, goal)
    assert need["action"] == "review_document" and need["blocking"] == 1, "the saved text is the one before the fix"
    why = document_fix.newest(goal["id"]).why
    assert why.startswith("docs/exports.md in") and "could not be read" in why, "the read's own error"
    assert need["what"] == said.fix_unread(why, 1), "the review finished: its fix merged and the read failed after"
    assert need["what"].startswith("Muxxy's fix of this goal's document merged. Then Muxxy could not read the document")
    assert "1 problem that blocks is still open." in need["what"] and "did not finish" not in need["what"]
    unread = [r for r in caplog.records if "could not be read after its fix merged" in r.getMessage()]
    assert len(unread) == 1, "logged once"
    host["files"]["docs/exports.md"] = FIXED
    again = client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR)
    assert again.status_code == 200, again.text
    assert specs.of(goal["id"])["text"] == FIXED and len(_reviews(tasks, goal)) == 2
    assert not [n for n in _needs(client, goal) if n["action"] == "review_document"], "a review started: the why is old"
    statuses = {f["id"]: f["status"] for f in document_review.rows(goal["id"])[0]["findings"]}
    assert statuses == {"d1-1": review_run.REVISED, "d1-2": review_run.OPEN}, "read at last: the fix's own revised"


def test_a_document_unread_after_its_fix_merged_keeps_its_review_and_files_no_second_fix(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, stop="improve")
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    review_task = document_review.rows(goal["id"])[0]["task_id"]

    _merged_unread(client, tasks, host, goal)

    [review] = document_review.rows(goal["id"])
    assert (review["state"], review["round"], review["task_id"]) == ("done", 1, review_task), (
        "the review stays as it ran"
    )
    assert document_review.reviewed([review]), "review 1 ran"
    shown = client.get(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).json()["review"]
    assert shown["started"] and shown["groups"]["blocking"] == ["d1-1"], "unread: the saved text is before the fix"
    [fix] = document_fix.rows(goal["id"])
    assert fix.state == "landed" and "could not be read" in fix.why
    [need] = _needs(client, goal)
    assert (need["blocking"], need["improve"]) == (1, False)

    improved = client.post(f"/v1/goals/{goal['id']}/document-improve", headers=OPERATOR)

    assert improved.status_code == 409 and improved.json()["detail"] == said.FIX_MERGED, "its fix merged: Review again"
    assert len(document_fix.rows(goal["id"])) == 1 and len(tracker.created) == 1, "one fix issue for one review"
    accepted = client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR)
    assert accepted.status_code == 200, accepted.text
    ended = _read(client, goal)
    assert (ended["status"], ended["ending"]) == ("paused", "accepted"), "accepted after its review, never unreviewed"


def test_a_document_unread_right_after_its_fix_merged_is_read_again_at_the_next_pass(world, host, caplog):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _fix_task(tasks, goal).update(pr_url=PR, status="ready")
    host["pulls"][7] = "merged"
    del host["files"]["docs/exports.md"]

    with caplog.at_level(logging.WARNING, logger="meta_harness.planner"):
        document_reviews.turn(client)
        document_reviews.turn(client)

    waiting = _read(client, goal)
    assert (waiting["status"], waiting["stage"]) == ("reviewing", "improve"), "the fix stays landed while Muxxy reads"
    fix = document_fix.newest(goal["id"])
    assert fix.state == "landed" and "could not be read" in fix.why
    assert document_review.rows(goal["id"])[0]["state"] == "done" and not _needs(client, goal)
    assert not [r for r in caplog.records if "could not be read after its fix merged" in r.getMessage()]
    assert (waiting["standing"]["reason"], waiting["standing"]["ask"]) == said.stage("improve", "merged"), (
        "the line at the top says the fix merged, never that it waits for the merge"
    )
    assert waiting["standing"]["stage"] == "improve"
    again = client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR)
    assert again.status_code == 409 and again.json()["detail"] == said.fix_reads_again(fix.why, 10)
    assert again.json()["detail"].startswith(
        "Muxxy's fix of the document merged. Then Muxxy could not read the document"
    )

    host["files"]["docs/exports.md"] = FIXED
    document_reviews.turn(client)

    moved = _read(client, goal)
    assert (moved["status"], moved["stage"]) == ("reviewing", "review")
    assert specs.of(goal["id"])["text"] == FIXED and len(_reviews(tasks, goal)) == 2, "the new version's review starts"
    assert document_fix.newest(goal["id"]).why == "", "the document was read: no reason is left on the fix"


def test_a_fix_that_gave_up_under_the_code_before_says_why_once(world, host):  # noqa: F811
    # The code before kept a whole sentence as why: "Muxxy could not read the document after its fix merged: <error>."
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _merged_unread(client, tasks, host, goal)
    error = document_fix.newest(goal["id"]).why
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.document_fix SET why = %s WHERE goal_id = %s",
            (f"Muxxy could not read the document after its fix merged: {error}.", goal["id"]),
        )

    [need] = _needs(client, goal)

    assert need["what"] == said.fix_unread(error, 1), "the read's error, said once"
    assert document_fix.unread(goal["id"], document_review.rows(goal["id"])) == f"{error}."


def test_the_time_muxxy_reads_again_counts_from_the_merge_not_the_fixs_last_change(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _fix_task(tasks, goal).update(pr_url=PR, status="ready")
    host["pulls"][7] = "merged"
    del host["files"]["docs/exports.md"]
    document_reviews.turn(client)
    fix = document_fix.newest(goal["id"])
    assert fix.landed_at and fix.why, "when it merged, and why the read failed"

    _a_day_since_the_merge(goal)
    document_reviews.turn(client)

    moved = _read(client, goal)
    assert (moved["status"], moved["stage"]) == ("reviewing", "review"), "a write since the merge moves no clock"


def test_review_again_that_reads_the_document_clears_why_it_could_not_be_read(world, host, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _merged_unread(client, tasks, host, goal)
    assert document_fix.newest(goal["id"]).why
    host["files"]["docs/exports.md"] = FIXED

    async def spent(*args, **kwargs):
        raise review_run.ReviewError("planning may spend no more this month. Raise the limit, then press Review again")

    monkeypatch.setattr(review_run, "start", spent)
    again = client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR)

    assert again.status_code == 409 and "planning may spend no more" in again.json()["detail"]
    assert specs.of(goal["id"])["text"] == FIXED
    assert document_fix.newest(goal["id"]).why == "", "the read worked, though the review did not start"
    assert not [n for n in _needs(client, goal) if "could not read" in n["what"]]


def _statuses(goal: dict) -> dict[str, str]:
    """The status of each finding of the goal's first review, by id."""
    return {f["id"]: f["status"] for f in document_review.rows(goal["id"])[0]["findings"]}


def _plan_prompt(tasks, goal: dict) -> str:
    """What the goal's planning task was asked."""
    return tasks.tasks[_read_goal(goal)["plan_task_id"]]["description"]


def _read_goal(goal: dict) -> dict:
    from meta_harness.planner import store

    with db.session(autocommit=True) as conn:
        return store.get(conn, goal["id"])


def test_accept_after_the_read_gave_up_plans_the_findings_the_merged_fix_applied_once_it_reads(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _merged_unread(client, tasks, host, goal)
    assert _statuses(goal) == {"d1-1": review_run.OPEN, "d1-2": review_run.OPEN}, "unread: the text is before the fix"
    host["files"]["docs/exports.md"] = FIXED

    accepted = client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR)

    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "planning"
    assert ("document_review_accepted", {"goal_id": goal["id"], "open": 0}) in events.events, "counted after the read"
    assert specs.of(goal["id"])["text"] == FIXED, "the plan reads the document as the fix left it"
    assert _statuses(goal) == {"d1-1": review_run.REVISED, "d1-2": review_run.OPEN}, "the fix applied d1-1 only"
    prompt = _plan_prompt(tasks, goal)
    assert "- d1-2 (advice)" in prompt and "- d1-1 (" not in prompt, "the plan lists the question nobody answered"


def test_accept_after_the_read_gave_up_on_a_goal_that_stops_after_review_counts_what_the_read_left_open(
    world,  # noqa: F811
    host,
):
    client, events, tracker, tasks = world
    goal = _goal(client, stop="review")
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    assert client.post(f"/v1/goals/{goal['id']}/document-improve", headers=OPERATOR).status_code == 200
    _merged_unread(client, tasks, host, goal)
    host["files"]["docs/exports.md"] = FIXED

    accepted = client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR)

    assert accepted.status_code == 200, accepted.text
    ended = _read(client, goal)
    assert (ended["status"], ended["ending"], ended["ending_said"]) == (
        "paused",
        "accepted",
        "Accepted with 0 open findings",
    )


def test_accept_on_a_yolo_goal_goes_on_when_the_event_service_does_not_answer(
    world,  # noqa: F811
    host,
    yolo_offered,
    monkeypatch,
    caplog,
):
    client, events, tracker, tasks = world
    goal = _goal(client, autonomy="yolo")
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _merged_unread(client, tasks, host, goal)
    host["files"]["docs/exports.md"] = FIXED
    read = events.read

    def down(*args, **kwargs):
        if kwargs.get("event_type") == "pull_request_summary":
            raise remote.Unreachable("events", "GET /v1/events")
        return read(*args, **kwargs)

    monkeypatch.setattr(events, "read", down)

    with caplog.at_level(logging.WARNING, logger="meta_harness.planner"):
        accepted = client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR)

    assert accepted.status_code == 200, accepted.text
    assert _statuses(goal) == {"d1-1": review_run.OPEN, "d1-2": review_run.OPEN}, "the next read revises them"
    assert [r for r in caplog.records if "could not read its document fix's summary" in r.getMessage()]
    monkeypatch.setattr(events, "read", read)
    asyncio.run(document_lives.read(_read_goal(goal), tracker, "dave", events))
    assert _statuses(goal)["d1-1"] == review_run.REVISED, "the next read revises what the fix applied"


def test_accept_while_the_document_still_cannot_be_read_plans_the_old_text_with_its_findings(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _merged_unread(client, tasks, host, goal)

    accepted = client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR)

    assert accepted.status_code == 200, accepted.text
    assert specs.of(goal["id"])["text"] == SPEC and _statuses(goal)["d1-1"] == review_run.OPEN
    assert "- d1-1 (blocking)" in _plan_prompt(tasks, goal), "the old text, with the findings that are on it"


def test_a_merged_fix_leaves_a_blocking_question_it_did_not_answer_open(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, WITH_QUESTION)

    moved = _merged(client, tasks, host, goal)

    assert moved["stage"] == "review" and len(_reviews(tasks, goal)) == 2
    assert _statuses(goal) == {"d1-1": review_run.REVISED, "d1-2": review_run.OPEN}, (
        "a goal that is not YOLO: no answer"
    )
    assert [f["id"] for f in document_review.still_blocking(document_review.rows(goal["id"]))] == ["d1-2"]
    assert "- d1-2 (blocking)" in str(document_review.plan_block(goal["id"]))


@pytest.mark.parametrize(
    ("summary", "revised"),
    [
        ("- d1-2: chose CSV", True),
        ("d1-2: Chose JSON, since the export reads it", True),
        # Only the skill's form is an answer: "chose", then the answer.
        ("d1-2: kept the `text` entry as words and left the check to `_choosable`, since a route adds scope", False),
        ("d1-2: chose", False),
        # A question the summary both answers and lists as left is left: its author sees the two.
        ("d1-2: chose CSV, since the export reads it\nLeft for the author: d1-2, since this adds a user", False),
        ("I left d1-2 open: it is scope.", False),
        ("- d1-2: left for the author, it changes scope", False),
        ("Left for the author: d1-2, since the route is outside Paths", False),
        # A line that names the question and no choice: a blocking question it revised would be asked of nobody.
        ("d1-2:", False),
        ("d1-2: deferred to the author because this adds scope", False),
        ("d1-2: CSV or JSON?", False),
    ],
)
def test_a_yolo_fix_revises_only_the_questions_its_summary_names_as_answered(
    world,  # noqa: F811
    host,
    yolo_offered,
    summary,
    revised,
):
    client, events, tracker, tasks = world
    goal = _goal(client, autonomy="yolo")
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, WITH_QUESTION)
    fix = _fix_task(tasks, goal)
    events.emit("pull_request_summary", {"pr_url": PR, "fix_round": 0, "text": summary}, task_id=fix["id"])

    _merged(client, tasks, host, goal)

    assert _statuses(goal) == {"d1-1": review_run.REVISED, "d1-2": review_run.REVISED if revised else review_run.OPEN}


@pytest.mark.parametrize(
    ("line", "ids"),
    [
        # What two fixes' summaries said on 2026-12-28. The second is not in the skill's form, so it names none.
        ("d1-5: chose `Unspoken`, since no route reads it", {"d1-5"}),
        ("d1-2 and d2-2: kept the `messages` entry with `text` as words, since a route adds scope", set()),
        ("d1-2 and d2-2: chose the `messages` entry with `text` as words", {"d1-2", "d2-2"}),
        ("Left for the author: d1-1 and d2-1, since those are outside Paths", set()),
        # The forms the locked skill gives, and those a run writes beside them.
        ("- `d1-2`, `d1-3`, and `d2-2`: chose CSV", {"d1-2", "d1-3", "d2-2"}),
        ("**d1-2:** chose CSV", {"d1-2"}),
        ("2. D1-2 & d1-3: chose CSV", {"d1-2", "d1-3"}),
        ("d1-2: went with CSV", set()),
        ("d1-2 and d2-2: left for the author, since each adds a user", set()),
        ("d1-2: left it open for now", set()),
        ("d1-2: left those lines as they are", set()),
        ("d1-2: not answered, it is about scope", set()),
        ("d1-2: no change, it is about scope", set()),
        ("d1-2: still open", set()),
        ("I chose CSV for d1-2: the export reads it", set()),
        # A line that is not "chose" and then an answer names none, however it reads: a question read as answered is
        # asked of nobody, and one read as open is only asked again.
        ("d1-2:", set()),
        ("d1-2: deferred to the author because this adds scope", set()),
        ("d1-2: should the export write CSV or JSON?", set()),
        ("d1-2: CSV", set()),
        ("d1-2: left out the header row, since no reader needs it", set()),
        ("d1-2: needs the author, it is about scope", set()),
        # "chose" with no answer after it, or with words that say nobody chose.
        ("d1-2: chose", set()),
        ("d1-2: chose.", set()),
        ("d1-2: chose to ask the author because this changes scope.", set()),
        ("d1-2: chose to leave it for the author", set()),
        ("d1-2: chose to leave out the header row, since no reader needs it", set()),
        ("d1-2: decided to wait for the author.", set()),
        ("d1-2: decided to defer to the author", set()),
        ("d1-2: kept it open for the author", set()),
        ("d1-2: chose not to answer, it is about scope", set()),
        ("d1-2: chose nothing yet", set()),
        # The first word after "chose" is read past any spacing and formatting.
        ("d1-2: chose  not to decide.", set()),
        ("d1-2: chose **not** to decide.", set()),
        ("d1-2: chose __not__ to decide.", set()),
        ("d1-2: chose: nothing", set()),
        ("d1-2: chosen", set()),
        ("d1-2: chose TBD, pending approval.", set()),
        ("d1-2: chose CSV, pending approval", set()),
        # The list of what is left for the author counts over an answer to the same finding.
        ("d1-2: chose CSV, since the export reads it.\nLeft for the author: d1-2, since this adds a user", set()),
        ("d1-2 and d1-3: chose CSV\n- **Left for the author:** `d1-3`", {"d1-2"}),
        ("d1-2: chose **CSV**, since the export reads it", {"d1-2"}),
        ("d1-2: chose CSV, or should it be JSON?", set()),
        ("d1-2: chose CSV for now and left it open", set()),
        ("d1-2: chose CSV, which the author may change", set()),
    ],
)
def test_a_summarys_choices_are_the_findings_a_line_names_before_a_colon_then_chose_and_an_answer(line, ids):
    summary = f"Wrote who may export.\n\n{line}\nChecked the rest.\n"
    assert document_improve.chosen(summary) == ids


def test_a_finding_left_for_the_author_under_any_of_its_ids_is_not_answered():
    """A later review that repeated a finding gave it a second id (review_run.ids_of), and a summary may use either."""
    finding = {"id": "d1-2", "repeats": ["d2-2"]}
    read = document_improve.read

    assert read("d1-2: chose CSV").answered(finding) and read("d2-2: chose CSV").answered(finding)
    assert not read("d1-2: chose CSV\nLeft for the author: d2-2, since this adds a user").answered(finding)
    assert not read("d2-2: chose CSV\nLeft for the author: d1-2").answered(finding)
    assert not read("d1-3: chose CSV").answered(finding)


def test_the_forms_the_locked_skill_and_the_prompt_give_read_as_they_say():
    skill, prompt = document_improve.skill_text(), prompts.source("document-improve-v1")
    chose = ["d1-2: chose CSV, since the export reads it", "d1-2 and d2-1: chose CSV, since the export reads it"]
    left = "Left for the author: d1-3"
    assert all(line in skill for line in (*chose, left)) and chose[0] in prompt and left in prompt
    assert [document_improve.chosen(line) for line in (*chose, left)] == [{"d1-2"}, {"d1-2", "d2-1"}, set()]


# Two questions that block, as the review of 2026-12-28 asked them: one the fix can answer, one outside its Paths.
TWO_QUESTIONS = {
    **BLOCKS,
    "findings": [
        {**BLOCKS["findings"][0], "body": "[completeness] It never says who may export. Question: Who may?"},
        WITH_QUESTION["findings"][1],
    ],
}


def _as_stored_before(goal: dict, host: dict, events, reviewed: str) -> None:
    """The goal's rows as the code of 2026-12-28 left them: a second review that recorded both questions again as
    findings of its own, one with its checked question empty, and a fix of that review which merged and was read, with
    the question its summary says it answered still open."""
    first = document_review.rows(goal["id"])[0]
    asked = [{**f, "status": review_run.OPEN, "asks": True} for f in first["findings"]]
    review_run.write(document_review.DOCUMENT, goal["id"], first["version"], findings=asked)
    again = [
        {**f, "id": f"d2-{n}", "says": f"Still open from {f['id']}. {f['says']}", "shown_change": ""}
        for n, f in enumerate(asked, start=1)
    ]
    review_run.write(document_review.DOCUMENT, goal["id"], reviewed, findings=again, state="done", summary="Two.")
    ids = [f["id"] for f in (*asked, *again)]
    fix = document_fix.add(goal["id"], 2, reviewed, document_fix.newest(goal["id"]).lands, ids, None, "planner")
    fix = document_fix.move(fix, document_fix.RUNNING, task_id="t-second", pr_url=PR)
    summary = "Named the format.\n\nd1-2 and d2-2: chose CSV as the format, since a second one would add scope\n"
    summary += "Left for the author: d1-1 and d2-1, since those are outside Paths"
    events.emit("pull_request_summary", {"pr_url": PR, "fix_round": 0, "text": summary}, task_id="t-second")
    _in_a_file(goal, host, FIXED + "\nAs CSV.\n")
    now = datetime.now(UTC)
    document_fix.move(fix, document_fix.LANDED, landed_at=now, read_at=now)


def test_one_open_question_is_counted_once_and_asked_past_the_round_limit(world, host, yolo_offered):  # noqa: F811
    """2026-12-28: the goal's page said 4 problems still block, and its banner asked for a third review."""
    client, events, tracker, tasks = world
    goal = _goal(client, autonomy="yolo")
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, TWO_QUESTIONS)
    _merged(client, tasks, host, goal)
    second = document_reviews.task_of(tasks, goal)
    second["status"] = "closed"
    _as_stored_before(goal, host, events, document_review.rows(goal["id"])[1]["version"])

    document_reviews.turn(client)

    assert _statuses(goal) == {"d1-1": review_run.OPEN, "d1-2": review_run.REVISED}
    assert len(_reviews(tasks, goal)) == 2, "the round limit is reached, and the document changed since"
    [need] = _needs(client, goal)
    assert (need["blocking"], need["questions"], need["limit"]) == (1, True, 0)
    assert need["what"] == said.review_waits(1, questions=True)
    page = client.get(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).json()
    assert "1 problem still blocks." in page["story"]["says"] and "fixed 1 of the 2 in" in page["story"]["says"]
    [blocks] = page["review"]["groups"]["blocking"]
    assert blocks == "d1-1" and next(f for f in page["review"]["findings"] if f["id"] == blocks)["change"] == "Who may?"


def test_a_document_that_changed_while_its_last_review_ran_still_asks_what_that_review_left(
    world,  # noqa: F811
    host,
    yolo_offered,
    monkeypatch,
):
    client, events, tracker, tasks = world
    monkeypatch.setattr(goal_types, "round_limit", lambda: 1)
    goal = _goal(client, autonomy="yolo")
    _in_a_file(goal, host)
    document_reviews.turn(client)
    _in_a_file(goal, host, FIXED)

    waiting = document_reviews.ends(client, events, tasks, goal, WITH_QUESTION)

    assert waiting["stage"] == "review" and not tracker.created, "no fix runs from a review of an older version"
    [need] = _needs(client, goal)
    assert (need["action"], need["blocking"], need["questions"]) == ("review_document", 2, False)
    assert need["what"] == said.review_waits(2)
    # The limit of one review is this test's own. Once it is back, the goal is owed a review, and its fix would be filed
    # in a later test's turn: a canceled goal does nothing there.
    assert client.post(f"/v1/goals/{goal['id']}/cancel", headers=OPERATOR).status_code == 200


def test_an_answer_is_read_from_a_merged_fixs_summary_only_while_its_change_is_the_newest(world, host, yolo_offered):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, autonomy="yolo")
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, TWO_QUESTIONS)
    _merged(client, tasks, host, goal)
    document_reviews.task_of(tasks, goal)["status"] = "closed"
    _as_stored_before(goal, host, events, document_review.rows(goal["id"])[1]["version"])
    _in_a_file(goal, host, SPEC + "\nAs the author wrote it.\n")

    document_reviews.turn(client)

    assert _statuses(goal) == {"d1-1": review_run.OPEN, "d1-2": review_run.OPEN}, "an edit since may undo the answer"


def test_a_merged_fix_that_left_the_document_as_it_was_keeps_its_findings_open(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)

    moved = _merged(client, tasks, host, goal, text=SPEC)

    assert (moved["status"], moved["stage"]) == ("reviewing", "review")
    assert [f["id"] for f in document_review.open_findings(document_review.rows(goal["id"]))] == ["d1-1", "d1-2"]
    assert [n["action"] for n in _needs(client, goal)] == ["review_document"], "it never passes as reviewed"


def test_an_edit_after_a_fix_that_left_the_document_as_it_was_is_not_credited_to_the_fix(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _merged(client, tasks, host, goal, text=SPEC)
    host["files"]["docs/exports.md"] = FIXED

    accepted = client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR)

    assert accepted.status_code == 200, accepted.text
    assert specs.of(goal["id"])["text"] == FIXED, "the plan reads the document as its author left it"
    assert _statuses(goal) == {"d1-1": review_run.OPEN, "d1-2": review_run.OPEN}, "the fix changed nothing"
    assert "- d1-1 (blocking)" in _plan_prompt(tasks, goal), "the plan lists what still blocks"


def _writes(monkeypatch, goal: dict) -> list[str]:
    """Each write of the goal's issues' progress (tracker_progress.write), by goal id."""
    from meta_harness.planner import tracker_progress

    written: list[str] = []
    write = tracker_progress.write

    async def counted(of_goal, *args, **kwargs):
        if of_goal["id"] == goal["id"]:
            written.append(of_goal["id"])
        return await write(of_goal, *args, **kwargs)

    monkeypatch.setattr(tracker_progress, "write", counted)
    return written


def test_a_tracker_told_no_progress_is_told_nothing_once_the_fix_merged(world, host, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _merged(client, tasks, host, goal)
    written = _writes(monkeypatch, goal)

    document_reviews.turn(client)
    document_reviews.turn(client)

    assert _fix_task(tasks, goal)["status"] == "closed", "the watch recorded the merge"
    assert not _untold(goal, tracker, tasks), "GitHub is told no merge: nothing is left to tell"
    assert written == [goal["id"], goal["id"]] and _progress(goal) is None, "each turn's watch tells it nothing"


def test_a_fix_whose_task_failed_is_told_once_and_not_written_again(world, host, told, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    ref = document_fix.newest(goal["id"]).ref
    _failed(_fix_task(tasks, goal))
    document_reviews.turn(client)
    assert _progress(goal) == "failed", "the tracker is told the task failed"
    before = list(told["told"])

    document_reviews.turn(client)
    document_reviews.turn(client)

    assert told["told"] == before and _progress(goal) == "failed", "it is never told done, and is told nothing twice"
    assert [one for one in told["told"] if one[0] == ref].count((ref, "failed")) <= 1


def test_the_fix_issue_is_told_after_a_turn_that_failed(world, host, told, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    ref = document_fix.newest(goal["id"]).ref
    _fix_task(tasks, goal).update(pr_url=PR, status="running")

    async def broken(*args, **kwargs):
        raise RuntimeError("the turn broke")

    monkeypatch.setattr(document_improve, "turn", broken)
    document_reviews.turn(client)

    assert (ref, PR) in told["told"], "told by the goal's watch, before its stage's turn"


def test_a_turn_canceled_as_the_planner_stops_tells_no_tracker(world, host, told, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _fix_task(tasks, goal).update(pr_url=PR, status="running")
    happened: list[str] = []
    write = tracker_progress.write

    async def counted(of_goal, *args, **kwargs):
        if of_goal["id"] == goal["id"]:
            happened.append("write")
        return await write(of_goal, *args, **kwargs)

    stage = document_improve.turn

    async def stopped(of_goal, *args, **kwargs):
        if of_goal["id"] == goal["id"]:
            happened.append("cancel")
            raise asyncio.CancelledError
        return await stage(of_goal, *args, **kwargs)

    monkeypatch.setattr(tracker_progress, "write", counted)
    monkeypatch.setattr(document_improve, "turn", stopped)

    with pytest.raises(BaseException):  # noqa: B017 - the cancel goes on up, in whatever form the portal gives it
        client.portal.call(client.app.state.reviews_turn)

    assert happened == ["write", "cancel"], "a planner that stops writes nothing more for the goal it was on"


def test_telling_a_fix_issue_waits_while_another_holds_the_goals_lock(world, host, told, monkeypatch):  # noqa: F811
    # A sweep and a follow-up write a goal's progress under its lock: the turn's write waits for it, so a tracker never
    # gets one comment twice.
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    ref = document_fix.newest(goal["id"]).ref
    _fix_task(tasks, goal).update(pr_url=PR, status="running")
    watched = sweep.watch_goal

    async def scenario() -> tuple[list, bool]:
        release, reached = asyncio.Event(), asyncio.Event()

        async def watching(of_goal, *args, **kwargs):
            if of_goal["id"] == goal["id"]:
                reached.set()
            return await watched(of_goal, *args, **kwargs)

        monkeypatch.setattr(sweep, "watch_goal", watching)

        async def hold() -> None:
            async with client.app.state.goal_lock(goal["id"]):
                await release.wait()

        async def look() -> tuple[list, bool]:
            # The turn waits for the lock before its watch: the watch is not reached while another holds it.
            await asyncio.sleep(0.2)
            seen = [one for one in told["told"] if one[0] == ref]
            waiting = not release.is_set() and not reached.is_set()
            release.set()
            return seen, waiting

        async def take_turn() -> None:
            await asyncio.sleep(0.01)
            await client.app.state.reviews_turn()

        _, (seen, waiting), _ = await asyncio.gather(hold(), look(), take_turn())
        return seen, waiting

    seen, waiting = client.portal.call(scenario)

    assert waiting and seen == [], "nothing is told while another holds the goal"
    assert (ref, PR) in told["told"], "told once the lock is let go"


def test_a_copy_that_does_not_lead_never_tells_a_fix_issue(world, host, told, monkeypatch):  # noqa: F811
    from meta_harness import passes

    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _fix_task(tasks, goal).update(pr_url=PR, status="running")
    called: list[str] = []
    watched = sweep.watch_goal

    async def counted(of_goal, *args, **kwargs):
        called.append(of_goal["id"])
        return await watched(of_goal, *args, **kwargs)

    monkeypatch.setattr(sweep, "watch_goal", counted)
    monkeypatch.setattr(passes, "_lead", passes._Lead("planner", None))

    client.portal.call(asyncio.wait_for, client.app.state.reviews_turn(), 10)

    assert goal["id"] not in called and told["told"] == [], "the copy that leads tells it at its next pass"


class _Own:
    """Muxxy's own tracker, beside a goal's GitHub tracker under WithOwn: it is told each task's progress."""

    scheme = "own"
    writes_progress = True


def test_under_with_own_a_github_fix_issue_is_owed_only_its_close(world, host, monkeypatch):  # noqa: F811
    from meta_harness.planner import tracker_progress
    from meta_harness.trackers.router import WithOwn

    client, events, tracker, tasks = world
    monkeypatch.setattr(tracker, "scheme", "github", raising=False)
    router = WithOwn(tracker, _Own())
    link = {"ref": f"github:{REPO}#9", "progress": None}
    task = {"id": "t-1", "status": "running", "pr_url": PR}
    assert router.writes_progress, "WithOwn says it writes progress, for its own issues"
    assert tracker_progress.owed(router, link, task) is None, "GitHub takes no progress comment"
    assert tracker_progress.owed(router, link, {**task, "status": "failed", "standing": dict(ASKED)}) is None
    merged = tracker_progress.owed(router, link, {**task, "status": "closed"})
    assert merged is not None and merged.status == DONE, "the merge's close reaches GitHub too"

    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _failed(_fix_task(tasks, goal))
    document_reviews.turn(client)
    assert not _untold(goal, router, tasks), "a failed fix tells GitHub nothing"


def test_an_issue_becomes_a_new_file_and_its_description_is_left_as_it_was(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    epic = tracker.add(REPO, 41, body=SPEC, labels=(), title="Exports")
    goal = _goal(client, stop="improve")
    with db.session(autocommit=True) as conn:
        specs.save(conn, goal["id"], "Exports", SPEC, "dave", specs.Lives(specs.ISSUE, ref=epic))

    document_reviews.ends(client, events, tasks, goal, BLOCKS)

    [row] = document_fix.rows(goal["id"])
    assert (row.repo, row.path, row.seed) == (REPO, "docs/exports.md", SPEC)
    fix = _fix_task(tasks, goal)
    assert f"Muxxy put it there as it read it from {epic}" in fix["description"]
    assert "first commit holds the document as Muxxy read it" in tracker.created[0].body
    fix.update(pr_url=PR, status="ready")
    document_reviews.turn(client)
    linked = [body for ref, body in tracker.comments if ref == epic and PR in body]
    assert len(linked) == 1 and "this description stays as it is" in linked[0]

    _merged(client, tasks, host, goal)

    assert tracker.issues[epic].body == SPEC, "Muxxy never edits the epic's description"
    saved = specs.of(goal["id"])
    assert (saved["source"], saved["repo"], saved["path"], saved["text"]) == ("file", REPO, "docs/exports.md", FIXED)


def test_an_upload_lands_in_a_new_file_named_for_it_and_never_rewrites_one(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    host["files"]["docs/exports.md"] = "another document"
    goal = _goal(client, stop="improve")

    document_reviews.ends(client, events, tasks, goal, BLOCKS)

    [row] = document_fix.rows(goal["id"])
    assert row.path == f"docs/exports-{goal['id'][-8:]}.md" and row.seed == SPEC
    assert _fix_task(tasks, goal)["paths"] == [row.path]


def test_only_questions_on_a_goal_that_is_not_yolo_file_no_fix(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)

    waiting = document_reviews.ends(client, events, tasks, goal, ASKS)

    assert (waiting["status"], waiting["stage"]) == ("reviewing", "review")
    assert not tracker.created and not document_fix.rows(goal["id"])
    [need] = _needs(client, goal)
    assert (need["action"], need["questions"], need["improve"]) == ("review_document", True, False)
    assert "only the document's author can answer it" in need["what"]
    refused = client.post(f"/v1/goals/{goal['id']}/document-improve", headers=OPERATOR)
    assert refused.status_code == 409 and refused.json()["detail"] == said.NOTHING_TO_IMPROVE


def test_a_yolo_fix_answers_the_questions_and_leaves_only_the_ones_it_did_not(world, host, yolo_offered):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, autonomy="yolo")
    _in_a_file(goal, host)

    document_reviews.ends(client, events, tasks, goal, WITH_QUESTION)

    fix = _fix_task(tasks, goal)
    assert "answer each question that is not about scope" in fix["description"]
    events.emit(
        "pull_request_summary",
        {"pr_url": PR, "fix_round": 0, "text": "Wrote who may export.\n\n- d1-2: chose CSV, since the export reads it"},
        task_id=fix["id"],
    )
    fix.update(pr_url=PR, status="running")
    document_reviews.turn(client)
    assert host["comments"] == [], "the one question was answered in the pull request, so none is left"


def test_a_yolo_summary_that_names_a_question_it_left_open_leaves_it_for_the_author(world, host, yolo_offered):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, autonomy="yolo")
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, WITH_QUESTION)
    fix = _fix_task(tasks, goal)
    events.emit(
        "pull_request_summary",
        {"pr_url": PR, "fix_round": 0, "text": "Wrote who may export. I left d1-2 open: the format is about scope."},
        task_id=fix["id"],
    )
    fix.update(pr_url=PR, status="running")

    document_reviews.turn(client)

    [(_, number, body)] = host["comments"]
    assert number == 7 and "- d1-2, line 1: CSV or JSON?" in body, "only a line that starts with its id is a choice"


def test_a_question_left_for_the_author_goes_on_the_pull_request_with_its_line(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, WITH_QUESTION)

    fix = _fix_task(tasks, goal)
    fix.update(pr_url=PR, status="running")
    document_reviews.turn(client)
    document_reviews.turn(client)

    [(repo, number, body)] = host["comments"]
    assert (repo, number) == (REPO, 7)
    assert said.QUESTIONS_LEFT in body and "- d1-2, line 1: CSV or JSON?" in body


def test_a_move_the_table_does_not_list_is_a_fault_that_filing_never_takes_for_a_failed_filing(world, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, stop="review")
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    review = document_review.rows(goal["id"])[-1]
    lands = document_lives.Lands(REPO, "docs/exports.md", True)
    fix = document_fix.add(goal["id"], int(review["round"]), review["version"], lands, ["d1-1"], SPEC, "")
    assert fix is not None and fix.state == document_fix.FILING

    with pytest.raises(document_fix.FixMoveError, match="never moves from filing to landed"):
        document_fix.move(fix, document_fix.LANDED)
    assert not isinstance(document_fix.FixMoveError("x"), ValueError), "never caught as a failure of the work"

    async def files_from_a_wrong_state(filing, *args):
        return document_fix.move(filing.fix, document_fix.LANDED)

    monkeypatch.setattr(document_improve, "_file", files_from_a_wrong_state)
    with pytest.raises(document_fix.FixMoveError):
        asyncio.run(document_improve.file_fix(_read_goal(goal), tracker, tasks, events, review_run.PLANNER))
    assert document_fix.newest(goal["id"]).state == document_fix.FILING, "not ended as a filing that failed"
    assert not [e for e in events.events if e[0] == "document_fix_ended"]


def test_a_move_another_pass_made_first_goes_on_from_the_fix_as_that_pass_left_it(world, host, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, stop="improve")
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, WITH_QUESTION)
    running = document_fix.newest(goal["id"])
    assert running.state == document_fix.RUNNING

    ended = document_fix.move(running, document_fix.ENDED, why="another pass ended it")
    assert ended is not None
    assert document_fix.move(running, document_fix.RUNNING, pr_url=PR) is None, "the stale move changes nothing"
    now = document_fix.move_or_read(running, document_fix.RUNNING, pr_url=PR)
    assert (now.state, now.why, now.pr_url) == (document_fix.ENDED, "another pass ended it", ended.pr_url)

    # The turn's own move races another pass: as it reads the fix's task, which a person's Retry runs again on a new
    # pull request, Review again leaves the fix. The turn goes on from the fix that left, and asks no move of it.
    _fix_task(tasks, goal).update(status="running", pr_url=PR)
    get = tasks.get

    def left_meanwhile(task_id: str) -> dict:
        document_fix.move(document_fix.newest(goal["id"]), document_fix.LEFT)
        return get(task_id)

    monkeypatch.setattr(tasks, "get", left_meanwhile)

    async def back() -> bool:
        return False

    assert asyncio.run(document_improve.turn(_read_goal(goal), tasks, events, tracker, back)) is False
    row = document_fix.newest(goal["id"])
    assert (row.state, row.pr_url) == (document_fix.LEFT, ended.pr_url), "nothing moved after the other pass"


def test_a_tracker_comment_that_fails_is_tried_again_alone_and_the_questions_are_posted_once(world, host, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    epic = tracker.add(REPO, 42, body=SPEC, labels=(), title="Exports")
    goal = _goal(client)
    with db.session(autocommit=True) as conn:
        specs.save(conn, goal["id"], "Exports", SPEC, "dave", specs.Lives(specs.ISSUE, ref=epic))
    document_reviews.ends(client, events, tasks, goal, WITH_QUESTION)
    fix = _fix_task(tasks, goal)
    fix.update(pr_url=PR, status="ready")
    comment = type(tracker).comment

    async def refused(self, ref, body):
        raise TrackerError("502 the tracker did not answer", retryable=True, status=502)

    monkeypatch.setattr(type(tracker), "comment", refused)
    document_reviews.turn(client)
    document_reviews.turn(client)

    assert len(host["comments"]) == 1, "the pull request's comment is posted once, whatever the tracker's does"
    assert wakes.waits_for_timer(goal["id"]), "the timer's turn posts the other one again"
    row = document_fix.newest(goal["id"])
    assert row.told_at and not row.linked_at
    monkeypatch.setattr(type(tracker), "comment", comment)
    document_reviews.turn(client)
    document_reviews.turn(client)

    assert len(host["comments"]) == 1
    assert len([body for ref, body in getattr(tracker, "comments", []) if ref == epic and PR in body]) == 1
    assert document_fix.newest(goal["id"]).linked_at
    _failed(fix)
    document_reviews.turn(client)
    assert client.post(f"/v1/goals/{goal['id']}/document-improve", headers=OPERATOR).status_code == 200
    document_reviews.turn(client)
    assert len(host["comments"]) == 1, "Improve again on the same open pull request posts nothing again"


def test_a_yolo_question_a_fix_left_open_is_about_scope_and_files_no_second_fix(world, host, yolo_offered):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, autonomy="yolo")
    _in_a_file(goal, host)
    only_question = {**ASKS, "findings": [WITH_QUESTION["findings"][1]]}
    document_reviews.ends(client, events, tasks, goal, only_question)
    assert len(tracker.created) == 1, "a YOLO goal's fix answers a question"

    _merged(client, tasks, host, goal)
    still_open = {
        "verdict": "changes",
        "summary": "It still asks.",
        "findings": [],
        "previous": [{"id": "d1-1", "fixed": False}],
    }
    document_reviews.ends(client, events, tasks, goal, still_open)

    assert len(tracker.created) == 1, "the question its fix left open is about scope: the author answers it"
    [need] = _needs(client, goal)
    assert need["action"] == "review_document" and need["questions"]


def test_a_fix_that_ends_without_landing_waits_with_improve_again_review_again_and_accept(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    fix = _fix_task(tasks, goal)
    fix.update(pr_url=PR, status="ready")
    host["pulls"][7] = "closed"

    document_reviews.turn(client)

    assert document_fix.rows(goal["id"])[0].state == "ended"
    [need] = _needs(client, goal)
    assert need["action"] == "improve_again" and need["asks"] == "Decide on the document's fix"
    assert "did not land: its pull request was closed without merging" in need["what"]
    assert _read(client, goal)["standing"]["state"] == "needs_you"

    accepted = client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR)

    assert accepted.status_code == 200, accepted.text
    moved = _read(client, goal)
    assert (moved["status"], moved["stage"]) == ("planning", "plan"), "it goes on to its plan"
    assert document_fix.newest(goal["id"]).state == "left" and not [
        need for need in stages.asks(moved) if need["action"] == "improve_again"
    ]
    assert "improve_again" not in [n["action"] for n in _needs(client, goal)]


def test_a_fix_task_closed_with_no_merged_pull_request_did_not_land(world, host):  # noqa: F811
    # A run closes its task with no pull request when the base branch has the work already, or when it needs a person.
    client, events, tracker, tasks = world
    goal = _goal(client, stop="improve")
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    fix = _fix_task(tasks, goal)
    fix.update(status="closed", status_reason="the base branch already has the work: it says who may export.")

    document_reviews.turn(client)

    still = _read(client, goal)
    assert (still["status"], still["stage"], still.get("ending")) == ("reviewing", "improve", None)
    assert document_fix.rows(goal["id"])[0].state == "ended"
    assert specs.of(goal["id"])["text"] == SPEC and len(_reviews(tasks, goal)) == 1, "the document was not fixed"
    [need] = _needs(client, goal)
    assert need["action"] == "improve_again" and "did not land: the base branch already has the work" in need["what"]


@pytest.mark.parametrize(
    ("pr_url", "reason", "merged"),
    [
        (PR, "", True),
        (PR, "Pull request #7 merged.", True),
        (PR, f"{ALREADY_DONE_REASON}it says who may export.", False),
        (PR, f"{NEEDS_PERSON_REASON} the change needs a new secret.", False),
        ("", "", False),
    ],
)
def test_a_closed_fix_task_merged_exactly_when_its_tracker_is_told_its_pull_request_merged(pr_url, reason, merged):
    task = {"id": "t-1", "status": "closed", "pr_url": pr_url, "status_reason": reason}

    assert document_improve._merged(task) is merged
    told = tracker_progress.told_for(task)
    assert (told is not None and told.key == tracker_progress.TOLD_DONE and bool(pr_url)) is merged


def test_the_banner_names_the_merge_the_fix_task_needs_as_the_list_does(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    fixing = _read(client, goal)["standing"]
    assert (fixing["state"], fixing["reason"]) == ("held", "Muxxy is fixing the document in a pull request")
    fix = _fix_task(tasks, goal)

    fix.update(pr_url=PR, status="ready")
    document_reviews.turn(client)

    [need] = _needs(client, goal)
    ready = _read(client, goal)["standing"]
    assert need["task_id"] == fix["id"], "at Standard its owner merges the fix"
    assert (ready["state"], ready["reason"]) == ("needs_you", said.stage("improve", "merge", 7)[0]), (
        "it names the merge"
    )
    assert ready["need"] == {"action": "merge", "key": need["key"]}, "and draws the button of the need the list serves"

    fix["standing"] = {
        "owner": "operator",
        "situation": "improve_merge_held",
        "reason": "it changes other files too",
        "ask": "Press Merge if the change is right.",
        "since": "2026-12-19T10:00:00+00:00",
    }
    [held] = _needs(client, goal)
    standing = _read(client, goal)["standing"]
    assert held["task_id"] == fix["id"]
    assert (standing["state"], standing["reason"]) == ("needs_you", said.stage("improve", "merge", 7)[0])
    assert standing["need"] == {"action": "merge", "key": held["key"]}


def test_improve_again_runs_the_same_fix_issue_again(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    fix = _fix_task(tasks, goal)
    _failed(fix)
    document_reviews.turn(client)

    again = client.post(f"/v1/goals/{goal['id']}/document-improve", headers=OPERATOR)

    assert again.status_code == 200, again.text
    assert fix["status"] == "queued" and len(tracker.created) == 1, "the same issue, its task retried"
    assert document_fix.rows(goal["id"])[0].state == "running"
    running = client.post(f"/v1/goals/{goal['id']}/document-improve", headers=OPERATOR)
    assert running.status_code == 409 and running.json()["detail"] == said.FIX_RUNNING
    assert client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR).status_code == 409


def test_improve_again_on_a_fix_whose_task_changed_says_so_and_names_its_steps_now(world, host, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _failed(_fix_task(tasks, goal))
    document_reviews.turn(client)
    steps = [{"step": "retry", "label": "Retry", "by": "person", "about": "Runs it again"}]

    def refuses(*_: Any, **__: Any) -> dict[str, Any]:
        raise StartRefused(checked.CHANGED, steps)

    monkeypatch.setattr(tasks, "retry", refuses)
    refused = client.post(f"/v1/goals/{goal['id']}/document-improve", headers=OPERATOR)

    assert refused.status_code == 409
    assert (refused.json()["detail"], refused.json()["next"]) == (checked.CHANGED, steps)
    assert document_fix.newest(goal["id"]).state == "ended", "it can be asked for again"


def test_a_failed_fix_task_the_task_manager_retries_stays_under_way(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    fix = _fix_task(tasks, goal)

    _failed(fix, RETRIES)
    document_reviews.turn(client)

    assert document_fix.newest(goal["id"]).state == "running", "the Task Manager owns the retry"
    assert "improve_again" not in [n["action"] for n in _needs(client, goal)]
    fix.update(status="queued", standing=None)
    document_reviews.turn(client)
    assert document_fix.newest(goal["id"]).state == "running"

    _failed(fix)
    document_reviews.turn(client)
    assert document_fix.newest(goal["id"]).state == "ended", "final once it asks a person"
    assert "improve_again" in [n["action"] for n in _needs(client, goal)]

    fix.update(status="queued", standing=None)
    document_reviews.turn(client)
    assert document_fix.newest(goal["id"]).state == "running", "a person's Retry on its page goes on with it"
    assert "improve_again" not in [n["action"] for n in _needs(client, goal)]


def test_an_ended_fixs_task_the_task_manager_retries_on_its_own_runs_the_fix_again(world, host):  # noqa: F811
    """The Task Manager reads every fix task of a reviewing goal as an active goal's task, by its kind, the one whose fix
    ended included: when it retries that task on its own, the fix is under way again, as on a person's Retry."""
    from meta_harness.supervisor import loop

    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    fix = _fix_task(tasks, goal)
    _failed(fix)
    document_reviews.turn(client)
    assert document_fix.newest(goal["id"]).state == "ended"
    assert loop._goal_state(_read_goal(goal), fix) == "active", "the Task Manager may move it on"

    _failed(fix, RETRIES)
    fix.update(status="queued", standing=None)
    document_reviews.turn(client)

    assert document_fix.newest(goal["id"]).state == "running", "the fix is under way again"
    assert "improve_again" not in [n["action"] for n in _needs(client, goal)]


def test_review_again_after_a_fix_ended_goes_back_to_review(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _fix_task(tasks, goal)["status"] = "canceled"
    document_reviews.turn(client)

    again = client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR)

    assert again.status_code == 200, again.text
    assert _read(client, goal)["stage"] == "review"
    assert document_fix.rows(goal["id"])[0].state == "left"
    assert len(_reviews(tasks, goal)) == 2


@pytest.fixture
def closes(monkeypatch, world) -> list[str]:  # noqa: F811
    """The tracker closes an issue as not planned, as GitHub does. Returns the refs it closed."""
    closed: list[str] = []

    async def close_unplanned(self, ref):
        self.issues[ref] = dataclasses.replace(self.issues[ref], state="closed")
        closed.append(ref)
        return True

    monkeypatch.setattr(type(world[2]), "close_unplanned", close_unplanned, raising=False)
    return closed


def test_accept_after_a_fix_ended_plans_the_document_as_it_is_without_the_fix_issue(world, host, closes):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    fix = _fix_task(tasks, goal)
    fix["status"] = "canceled"
    document_reviews.turn(client)
    ref = document_fix.newest(goal["id"]).ref

    accepted = client.post(f"/v1/goals/{goal['id']}/document-review/accept", headers=OPERATOR)

    assert accepted.status_code == 200, accepted.text
    moved = _read(client, goal)
    assert (moved["status"], moved["stage"]) == ("planning", "plan")
    assert document_fix.rows(goal["id"])[0].state == "left"
    assert membership.gone([fix]) == {fix["id"]}, "its task is no longer the goal's work"
    assert ref not in [i["ref"] for i in moved["issues"]], "the goal holds the fix issue no longer"
    assert closes == [ref] and tracker.issues[ref].state == "closed"
    [(_, why)] = [(r, body) for r, body in tracker.comments if r == ref]
    assert "Closed as not planned: dave accepted the goal's document as it is, so Muxxy will not make" in why
    plan = tasks.tasks[moved["plan_task_id"]]
    assert ref not in plan["description"], "the plan does not plan over the fix issue"
    with db.session(autocommit=True) as conn:
        from meta_harness.planner import store

        assert ref in store.gone_refs(conn, goal["id"]), "so the goal can be met once its plan's work is done"


def test_a_left_fix_runs_again_on_a_new_issue_the_goal_holds(world, host, closes):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _fix_task(tasks, goal)["status"] = "canceled"
    document_reviews.turn(client)
    row = document_fix.newest(goal["id"])
    improving = _read(client, goal)
    asyncio.run(document_improve.leave(improving, tracker, tasks, events, "dave", accepted=False))
    assert closes == [row.ref] and document_fix.newest(goal["id"]).state == "left"

    again = asyncio.run(
        document_improve.again(improving, document_fix.newest(goal["id"]), tracker, tasks, events, "dave")
    )

    assert again is not None and again.state == "running"
    assert again.ref != row.ref and len(tracker.created) == 2, "the closed issue is never run again: a new one"
    assert _fix_task(tasks, goal)["external_ref"] == again.ref
    assert again.ref in [i["ref"] for i in _read(client, goal)["issues"]], "the goal holds the new issue"


def test_the_loop_stops_at_the_round_limit(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    _merged(client, tasks, host, goal)
    document_reviews.ends(client, events, tasks, goal, {**BLOCKS, "previous": [{"id": "d1-1", "fixed": False}]})
    assert len(tracker.created) == 2, "the second review left a fix: a second fix issue, for that review"

    _merged(client, tasks, host, goal, FIXED + "\nThird.\n")

    assert len(_reviews(tasks, goal)) == 2, "two reviews started unasked: no third until a person asks"
    [need] = _needs(client, goal)
    assert need["action"] == "review_document" and need["limit"] == 2
    assert need["what"] == said.review_limit(2), "nothing else is asked: every finding the fixes applied is revised"
    assert client.post(f"/v1/goals/{goal['id']}/document-review", headers=OPERATOR).status_code == 200
    assert len(_reviews(tasks, goal)) == 3, "a person's Review again starts the count again"


def test_improve_the_document_on_a_waiting_review_improves_it_and_stops_after_improve(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, stop="review")
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    assert not tracker.created, "a goal that stops after its review waits for its owner"

    improved = client.post(f"/v1/goals/{goal['id']}/document-improve", headers=OPERATOR)

    assert improved.status_code == 200, improved.text
    moved = improved.json()
    assert (moved["status"], moved["stage"], moved["stop"]) == ("reviewing", "improve", "improve")
    assert len(tracker.created) == 1
    _merged(client, tasks, host, goal)
    ended = document_reviews.ends(
        client, events, tasks, goal, {**document_reviews.CLEAN, "previous": [{"id": "d1-1", "fixed": True}]}
    )
    assert (ended["status"], ended["ending"]) == ("paused", "improved")


def test_improve_this_document_after_a_review_improves_it_and_stops_after_improve(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client, stop="review")
    _in_a_file(goal, host)
    advice = {**BLOCKS, "verdict": "clean", "findings": [{**BLOCKS["findings"][0], "blocking": False}]}
    ended = document_reviews.ends(client, events, tasks, goal, advice)
    assert (ended["ending"], ended["moves"]) == (
        "reviewed",
        ["improve_document", "plan_document", "plan_build_document", "cancel", "change", "follow_up"],
    )
    [need] = _needs(client, goal)
    assert need["action"] == "improve_document" and need["what"] == said.stopped_said("reviewed")
    assert need["stops"] == ["improve", "plan", "build"], "the review's advice leaves a fix, so Improve is offered"

    pressed = client.post(f"/v1/goals/{goal['id']}/resume", json={"stop": "improve"}, headers=OPERATOR)

    assert pressed.status_code == 200, pressed.text
    moved = _read(client, goal)
    assert (moved["status"], moved["stage"], moved["stop"]) == ("reviewing", "improve", "improve")
    assert len(tracker.created) == 1, "the review's advice is fixed in a pull request"


def test_stop_after_build_reviews_improves_when_a_finding_blocks_plans_then_builds(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)

    improving = document_reviews.ends(client, events, tasks, goal, BLOCKS)
    assert (improving["stage"], len(tracker.created)) == ("improve", 1)
    _merged(client, tasks, host, goal)
    planning = document_reviews.ends(
        client, events, tasks, goal, {**document_reviews.CLEAN, "previous": [{"id": "d1-1", "fixed": True}]}
    )

    assert (planning["status"], planning["stage"], planning["stop"]) == ("planning", "plan", "build")
    stages = [
        (p["from"], p["to"]) for kind, p in events.events if kind == "goal_stage_moved" and p["goal_id"] == goal["id"]
    ]
    assert stages == [("review", "improve"), ("improve", "review"), ("review", "plan")]


def test_a_review_that_passes_with_advice_on_a_goal_that_builds_goes_on_to_its_plan(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    advice = {**BLOCKS, "verdict": "clean", "findings": [{**BLOCKS["findings"][0], "blocking": False}]}

    moved = document_reviews.ends(client, events, tasks, goal, advice)

    assert (moved["status"], moved["stage"]) == ("planning", "plan") and not tracker.created


async def test_new_task_makes_only_a_document_fix_for_a_reviewing_goal_and_never_one_for_another(world, host):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    fix = _fix_task(tasks, goal)
    assert fix["kind"] == kinds.DOCUMENT_FIX, "the improve stage makes its task as a document's fix"
    reviewing = _read_goal(goal)

    for ref in (f"github:{REPO}#999999", fix["external_ref"]):
        with pytest.raises(sweep.Unplanned, match="reviewing its document"):
            await sweep.new_task(tasks, reviewing, ref, repo=REPO, title="t", description="d")
    ref = f"github:{REPO}#999998"
    made = await sweep.new_task(tasks, reviewing, ref, kind=kinds.DOCUMENT_FIX, repo=REPO, title="t")
    assert (made["external_ref"], made["kind"]) == (ref, kinds.DOCUMENT_FIX)
    active = {**reviewing, "status": "active"}
    with pytest.raises(sweep.Unplanned, match="fixes goal"):
        await sweep.new_task(tasks, active, f"github:{REPO}#999997", kind=kinds.DOCUMENT_FIX, repo=REPO, title="t")


def test_a_canceled_fix_task_of_an_active_goal_is_never_made_again_from_its_issue(world, host):  # noqa: F811
    """By its kind (kinds.DOCUMENT_FIX)."""
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    fix = _fix_task(tasks, goal)
    fix.update(status="canceled", status_reason="canceled by an operator")
    with db.session(autocommit=True) as conn:
        conn.execute("UPDATE planner.goal SET status = 'active', plan_approved_at = now() WHERE id = %s", (goal["id"],))
    # A person labels the fix issue with the goal's label, so the goal's sweep lists it.
    ref = fix["external_ref"]
    tracker.issues[ref] = dataclasses.replace(tracker.issues[ref], labels=[_read_goal(goal)["label"]])
    made = len(tasks.tasks)

    swept = client.post(f"/v1/goals/{goal['id']}/sweep", headers=OPERATOR)

    assert swept.status_code == 200, swept.text
    assert (swept.json()["retaken"], swept.json()["errors"]) == ([], []), "the sweep never tries to make it again"

    assert len(tasks.tasks) == made and fix["status"] == "canceled", "it runs again only on Improve again"


def test_the_tasks_a_reviewing_goal_runs_are_the_kinds_its_review_and_improve_stages_make(world, host):  # noqa: F811
    """kinds.WHILE_REVIEWING is the one list of them: the scheduler admits them while every other task of the goal
    waits, and sweep.new_task makes no other task for a reviewing goal."""
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)

    document_reviews.ends(client, events, tasks, goal, BLOCKS)

    made = {t["kind"] for t in tasks.tasks.values() if t.get("goal_id") == goal["id"]}
    assert made == set(kinds.WHILE_REVIEWING)


@pytest.mark.parametrize("ran_before", [False, True])
async def test_no_ordinary_task_is_ever_made_from_a_fix_issue_of_an_active_goal(world, host, ran_before):  # noqa: F811
    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    fix = _fix_task(tasks, goal)
    fix.update(status="canceled", status_reason="canceled by an operator")
    with db.session(autocommit=True) as conn:
        conn.execute(
            "UPDATE planner.goal SET status = 'active', plan_approved_at = now(), stage = 'build' WHERE id = %s",
            (goal["id"],),
        )
    made = len(tasks.tasks)

    with pytest.raises(sweep.Unplanned, match="fixes goal .* document, which runs only while the goal reviews it"):
        await sweep.new_task(tasks, _read_goal(goal), fix["external_ref"], ran_before=ran_before, repo=REPO, title="t")
    with pytest.raises(sweep.Unplanned, match="runs only while the goal reviews it"):
        await sweep.new_task(
            tasks, _read_goal(goal), fix["external_ref"], kind=kinds.DOCUMENT_FIX, repo=REPO, title="t"
        )

    assert len(tasks.tasks) == made


def test_the_fix_task_is_an_active_goals_task_to_the_task_manager_by_its_kind(
    world,  # noqa: F811
    host,
):
    from meta_harness.supervisor import loop

    client, events, tracker, tasks = world
    goal = _goal(client)
    _in_a_file(goal, host)
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    fix = _fix_task(tasks, goal)
    row = _read_goal(goal)

    assert loop._goal_state(row, fix) == "active"
    assert loop._goal_state(row, {"id": "t-other", "kind": ""}) == "reviewing"
    assert loop._goal_state(row, {"id": fix["id"], "kind": ""}) == "reviewing", "its kind says, never its fix's row"
    assert loop._goal_state(None, fix) == "none"


def _filing(client, events, tasks) -> tuple[dict, document_fix.Fix]:
    """A goal whose review left a blocking finding, and its fix filing."""
    goal = _goal(client, stop="review")
    document_reviews.ends(client, events, tasks, goal, BLOCKS)
    review = document_review.rows(goal["id"])[-1]
    lands = document_lives.Lands(REPO, "docs/exports.md", True)
    fix = document_fix.add(goal["id"], int(review["round"]), review["version"], lands, ["d1-1"], SPEC, "")
    assert fix is not None and fix.state == document_fix.FILING
    return goal, fix


def test_a_failed_filing_whose_fix_another_pass_moved_first_records_no_end(world, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal, fix = _filing(client, events, tasks)

    async def another_pass_files_it_then_this_one_fails(filing, *args):
        # The other pass's filing made the task: the fix runs.
        assert document_fix.move(filing.fix, document_fix.RUNNING) is not None
        raise TrackerError("the tracker did not answer")

    monkeypatch.setattr(document_improve, "_file", another_pass_files_it_then_this_one_fails)
    got = asyncio.run(document_improve.file_fix(_read_goal(goal), tracker, tasks, events, review_run.PLANNER))

    assert got is not None and got.state == document_fix.RUNNING, "the fix as the other pass left it"
    assert document_fix.newest(goal["id"]).state == document_fix.RUNNING
    assert not [e for e in events.events if e[0] == "document_fix_ended"], "this ending never happened"


def test_a_failed_filing_still_filing_ends_the_fix_and_records_it_once(world, monkeypatch):  # noqa: F811
    client, events, tracker, tasks = world
    goal, fix = _filing(client, events, tasks)

    async def fails(filing, *args):
        raise TrackerError("the tracker did not answer.")

    monkeypatch.setattr(document_improve, "_file", fails)
    got = asyncio.run(document_improve.file_fix(_read_goal(goal), tracker, tasks, events, review_run.PLANNER))

    assert got is not None and (got.state, got.why) == (document_fix.ENDED, "the tracker did not answer")
    ended = [e for e in events.events if e[0] == "document_fix_ended"]
    assert len(ended) == 1 and ended[0][1]["state"] == document_fix.ENDED
