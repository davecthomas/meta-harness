"""Where each of a goal's issues stands on its Board, and what a person may do about it, decided once.

The console's Board and issue cards once worked this out in the browser from each issue's raw fields:
which column a card sits in, the line under it, whether Fix with AI shows, what removing it does, whether a
set-aside issue offers Try again, and which tasks closed because their work was already done. A page that
decides for itself is how pages came to disagree with the list of what needs the operator. So the goal's
issues are served with these answers (`place`), worked out from the same records and the same list
(planner/needs.py), and the console draws them.

Columns:

    attention   the list of needs asks about it (needs.of_goal): the one way into Needs attention
    queued      its task waits to start, or it has no task yet and starts without Muxxy working on it now: the
                planner's next pass gives it one, or it waits on other issues, a person, its goal or a system
    running     its task is at work, or Muxxy works on it before it has one: a planning run decides on it, or Muxxy
                tries again to split it
    review      its pull request is open
    done        its work is finished, or every issue it was split into is
    stopped     its task failed, the goal goes on or ended without it, or nothing moves it (issue_standing.NOBODY),
                and nobody is asked about it
    canceled    its task was canceled, the goal's Cancel included, and nobody is asked about it. A task canceled
                because its issue closed elsewhere is in done (`finished`)

An issue an outside system holds (`held_by_system`) is never in attention or stopped, and offers nothing: it
goes on once that system is back. Neither is one whose task Muxxy holds for something it watches and sends back
itself (actions.held_by_muxxy): its card says what it waits for.

A card shows its line (`says`) under its status only when the line adds to that status (`says_shown`): what Muxxy
does about failed checks, a check that stopped, what a held task waits for, an issue it waits on that needs you.
Every other line repeats the status.

What moves an issue with no task next is issue_standing.py's to say. Its answer is on the row (`standing`), and the
issue's column, line, status and panel are read from it: only an issue whose task waits to start is said to be queued.
"""

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any, NamedTuple
from urllib.parse import quote

from meta_harness import outside, shown
from meta_harness import said as plain_words
from meta_harness.planner import actions as all_actions
from meta_harness.planner import needs as all_needs
from meta_harness.planner import issue_standing, membership, plans, splits
from meta_harness.run_service.shared import ALREADY_DONE_REASON
from meta_harness.supervisor import failures, moves
from meta_harness.tasks import kinds as task_kinds

# The Board's columns: a task's stage (shown.STAGES), and Needs attention for what the list of needs asks about.
CANCELED = "canceled"
COLUMNS = (shown.QUEUED, shown.RUNNING, shown.REVIEW, shown.DONE, "attention", shown.STOPPED, CANCELED)
# How a task's status is named in a sentence (the console's statusLabel, lowercased).
STATUS_WORDS = {"closed": "done", "failed": "failed", "canceled": "canceled"}
# The column of an open issue with no task, by what moves it next. A planning run's own card is in Running, and so is
# the issue it decides on.
NO_TASK_COLUMNS = {
    issue_standing.PLANNING: shown.RUNNING,
    issue_standing.MUXXY: shown.RUNNING,
    issue_standing.START: shown.QUEUED,
    issue_standing.ISSUES: shown.QUEUED,
    issue_standing.OUTSIDE: shown.QUEUED,
    # Needs attention, whenever the list of needs asks about it (`column`).
    issue_standing.PERSON: shown.QUEUED,
    issue_standing.BUILD: shown.QUEUED,
    issue_standing.GOAL: shown.QUEUED,
    issue_standing.NOBODY: shown.STOPPED,
}
# The goal statuses under which a set-aside issue can be tried again: an active goal takes it back, and a met
# one reopens for it.
RETRIES_SET_ASIDE = ("active", "met")
# The kinds a task's status records while Muxxy works on failed checks: a fix run, and the default branch's
# checks being run again (said.py KINDS).
_FIXING_CHECKS = ("fixing_checks", *failures.BASE_KINDS)


def held_by_system(row: dict, task: dict | None) -> str | None:
    """The id of the outside system that holds the issue: its task's, or for an issue with no task, the one its
    standing names. None when none holds it."""
    if task:
        return all_needs.held_by(task)
    standing = row.get("standing")
    return (standing.system if standing else "") or None


def replaced(row: dict, task: dict | None = None) -> bool:
    """Whether the issue's parts run in its place and it has no work of its own going on. The planner decides the
    first (splits.view). A task of its own still at work, or whose pull request is ready, shows as it is; one
    that waits on its budget, or was refused, does no work of its own. task: its task as the Task API serves it,
    for a row that does not carry the task's fields (counts)."""
    if not row.get("replaced"):
        return False
    held = shown.waits_on_person({"waiting_on": row.get("task_waiting_on")}) or shown.waits_on_person(task or {})
    if held or row.get("refused_reason"):
        return True
    return row_stage(row, task) not in (shown.RUNNING, shown.REVIEW)


def has_card(row: dict, task: dict | None = None) -> bool:
    """Whether the issue is the goal's work in its own right: it gets a card, can take a need, and is counted
    wherever the goal's issues are counted. A split issue whose parts run in its place (`replaced`) is none of
    these, since its parts do its work. Served as each row's `card` (place), the one rule the console reads."""
    return not replaced(row, task)


def counts(link: dict, task: dict | None = None) -> bool:
    """has_card for an issue as the planner's records hold it, its link and its task: for a count the planner makes
    from those records, so it counts the issues the Board draws a card for."""
    return has_card({**link, **splits.view(link)}, task)


def task_facts(row: dict, task: dict | None = None) -> dict:
    """The issue's task as the stage and the shown status read it: the task the Task API served, or the fields of
    it the issue's row carries."""
    return task or {
        "status": row.get("task_status"),
        "reason_kind": row.get("task_reason_kind"),
        "pr_url": row.get("pr_url"),
        "waiting_on": row.get("task_waiting_on"),
    }


def row_stage(row: dict, task: dict | None = None) -> str:
    """Where the issue's own work stands (shown.STAGES): its task's stage, and for an issue with no task, In review
    while a pull request is open for it, Done once closed or merged, else Queued."""
    if task or row.get("task_id") or row.get("task_status"):
        return shown.stage(task_facts(row, task))
    if row.get("state") == "closed" or row.get("pr_state") == "merged":
        return shown.DONE
    if pull_request_open(row):
        return shown.REVIEW
    return shown.QUEUED


def stands_in(row: dict) -> str:
    """The stage whose column holds the issue's card: its own work's (row_stage), and for an open issue with neither a
    task nor a pull request, the one for what moves it next (NO_TASK_COLUMNS). Stopped for one with no standing: its
    goal goes on or ended without it."""
    if row.get("task_id") or row.get("task_status") or finished(row) or pull_request_open(row):
        return row_stage(row)
    standing = row.get("standing")
    return NO_TASK_COLUMNS[standing.mover] if standing else shown.STOPPED


def pull_request_open(row: dict) -> bool:
    """Whether the issue's pull request is open: neither closed nor merged."""
    return bool(row.get("pr_url")) and row.get("pr_state") not in ("closed", "merged")


def finished(row: dict) -> bool:
    """Whether the issue's own work is done. One with a task is done only once the task ended as done (a task
    canceled because its issue closed elsewhere counts, but not one the goal's Cancel ended, even when Cancel
    closed its issue); one with no task once it is closed or merged."""
    if row.get("task_id") or row.get("task_status"):
        status = row.get("task_status")
        if status == "canceled" and row.get("task_goal_ended") == "canceled":
            return False
        return status == "closed" or (status == "canceled" and row.get("state") == "closed")
    return row.get("state") == "closed" or row.get("pr_state") == "merged"


def in_place(row: dict) -> list[str] | None:
    """The issues that run in an open issue's place; None when it runs itself or is done."""
    if row.get("state") == "closed" or row.get("pr_state") == "merged" or not replaced(row):
        return None
    return list(row.get("split_into") or []) or None


def _over(ref: str, by_ref: dict[str, dict], path: frozenset[str]) -> bool:
    row = by_ref.get(ref)
    if row is None or ref in path:
        return False
    parts = in_place(row)
    return all(_over(p, by_ref, path | {ref}) for p in parts) if parts else finished(row)


def _leaves(ref: str, by_ref: dict[str, dict], path: frozenset[str]) -> list[dict]:
    """The parts that do an open split issue's work, through any split again, each once. A cycle adds nothing."""
    row = by_ref.get(ref)
    if row is None or ref in path:
        return []
    parts = in_place(row)
    if not parts:
        return [row]
    found: dict[str, dict] = {}
    for part in parts:
        for leaf in _leaves(part, by_ref, path | {ref}):
            found.setdefault(leaf["ref"], leaf)
    return list(found.values())


def parts_of(row: dict, by_ref: dict[str, dict], needed: set[str]) -> dict[str, list[str]]:
    """How an open split issue's parts stand, by the refs in each state: done, needs (the list of needs asks
    about it), at work (Running), in review, stopped and waiting (not started yet). Each part's stage decides,
    as its own card's column does."""
    states: dict[str, list[str]] = {
        "done": [], "needs": [], "at_work": [], "in_review": [], "stopped": [], "waiting": []
    }  # fmt: skip
    by_stage = {shown.RUNNING: "at_work", shown.REVIEW: "in_review", shown.STOPPED: "stopped"}
    for part in row.get("split_into") or []:
        for leaf in _leaves(part, by_ref, frozenset({row["ref"]})):
            ref = leaf["ref"]
            if finished(leaf):
                state = "done"
            elif ref in needed:
                state = "needs"
            elif leaf.get("refused_reason"):
                state = "stopped"
            else:
                state = by_stage.get(stands_in(leaf), "waiting")
            if ref not in states[state]:
                states[state].append(ref)
    return states


def split_column(row: dict, by_ref: dict[str, dict], needed: set[str] | None = None) -> str:
    """Where an open split issue stands, from its parts. Done once every part is done, Needs attention while a
    part needs a person, Stopped when a part stopped and none is running or in review, Running while a part (or
    its own task) runs, In review while one is in review, else Queued: its parts that are left wait their turn,
    and none of them runs. A split issue whose parts only waited used to show as Running, in a paused goal too,
    where nothing could start; one whose parts were in review did too."""
    states = parts_of(row, by_ref, needed or set())
    own = row_stage(row) if row.get("task_id") or row.get("task_status") else None
    if not any(states.values()):
        return "running"
    if not any(states[s] for s in ("needs", "at_work", "in_review", "stopped", "waiting")):
        return "done"
    if states["needs"]:
        return "attention"
    if states["stopped"] and not (states["at_work"] or states["in_review"]):
        return "stopped"
    if states["at_work"] or own == shown.RUNNING:
        return "running"
    if states["in_review"] or own == shown.REVIEW:
        return "review"
    return "queued"


def _set_aside(row: dict) -> bool:
    """Whether the goal set the issue aside and it is still open: it goes on without it, so it is Stopped."""
    return bool(row.get("set_aside")) and row.get("state") != "closed"


def column(
    row: dict,
    by_ref: dict[str, dict],
    asked: bool,
    held: str | None,
    needed: set[str] | None = None,
    paused: bool = False,
    waits: bool = False,
) -> str:
    """The issue's column (COLUMNS). asked: the list of needs asks about it. held: the outside system holding it.
    needed: the refs the list of needs asks about, for a split issue's parts. paused: the goal is, so a task that
    holds for the pause is Queued, never Running. waits: Muxxy holds its task for something it watches
    (actions.held_by_muxxy), which places it as work an outside system holds."""
    if asked and not held:
        return "attention"
    if row.get("state") != "closed" and row.get("pr_state") != "merged" and replaced(row):
        return split_column(row, by_ref, needed)
    if finished(row):
        return "done"
    stage = stands_in(row)
    watched = bool(held) or waits
    if not watched and (stage == shown.STOPPED or row.get("refused_reason") or _set_aside(row)):
        canceled = row.get("task_status") == CANCELED and not row.get("refused_reason")
        return CANCELED if canceled else "stopped"
    # A task an outside system or Muxxy holds may have stopped while its pull request is still open: it is in review.
    if stage == shown.REVIEW or (watched and pull_request_open(row)):
        return "review"
    if stage == shown.RUNNING and not (paused and row.get("task_reason_kind") == PAUSED_KIND):
        return "running"
    return "queued"


def _short(ref: str) -> str:
    """The ref without its tracker's prefix, as a card names it."""
    return re.sub(r"^[a-z]+:", "", ref)


def _fixing_checks(task: dict | None) -> str:
    """What Muxxy is doing about a task's failed checks, in its own words, when its reason says."""
    if (task or {}).get("reason_kind") in _FIXING_CHECKS:
        return plain_words.inline(str((task or {}).get("status_reason") or ""))
    return ""


# The kind a task's status records while it holds because its goal is paused (said.py paused_with_goal).
PAUSED_KIND = "paused_with_goal"
# The statuses of an issue with no task: a planning run decides on it, or its goal only planned and it waits for Build
# this plan (issue_standing.BUILD).
PLANNING, NOT_BUILT = "planning", "not_built"


@dataclass(frozen=True)
class Line:
    """A card's line (says), and whether the card shows it under its status (`more`): only a line
    that adds to the status does. The console decides nothing from the words."""

    text: str
    more: bool = False


def waits_said(task: dict) -> str:
    """What a task Muxxy holds waits for (actions.held_by_muxxy), in the words its page says it: the Task Manager's
    sentence for its standing, else the task's own status sentence, while the Task Manager has not looked since the
    task last changed."""
    standing = task.get("standing") or {}
    served = standing.get("said") if standing and not moves.behind(standing, task) else None
    words = (served or task.get("said") or {}).get("text")
    return str(words or plain_words.say(task.get("status_reason")).text)


def says(
    row: dict,
    where: str,
    by_ref: dict[str, dict],
    need: dict | None,
    held: str | None,
    ended: bool,
    task: dict | None,
    needed: set[str],
    paused: bool = False,
) -> str:
    """A card's line (line), without whether a card shows it."""
    return line(row, where, by_ref, need, held, ended, task, needed, paused).text


def line(
    row: dict,
    where: str,
    by_ref: dict[str, dict],
    need: dict | None,
    held: str | None,
    ended: bool,
    task: dict | None,
    needed: set[str],
    paused: bool = False,
) -> Line:
    """A card's line: where the issue stands, and what it waits for. needed: the refs the list
    of needs asks about. An issue an outside system holds says that system's one sentence, and one whose task Muxxy
    holds says what it waits for. paused: the goal is, so a task that has not started, or holds for it, says so, and
    one whose coding run is finishing says that."""
    if need and not held:
        return Line(f"Needs you: {need.get('asks') or need.get('what') or ''}")
    if held:
        return Line(outside.waits(held))
    if task and all_actions.held_by_muxxy(task):
        return Line(waits_said(task), more=True)
    return Line(*_where(row, where, by_ref, ended, task, needed, paused))


def _where(
    row: dict,
    where: str,
    by_ref: dict[str, dict],
    ended: bool,
    task: dict | None,
    needed: set[str],
    paused: bool,
) -> tuple[str, bool]:
    """The line of an issue nobody is asked about and nothing holds, and whether it adds to the card's status."""
    parts = len(row.get("split_into") or [])
    if replaced(row):
        state = (
            "closed"
            if row.get("state") == "closed"
            else "all done"
            if where == "done" and row.get("pr_state") != "merged"
            else "open"
        )
        return f"Split{f' into {parts}' if parts else ''}: {state}", False
    if where == "done":
        return "Done", False
    if not (row.get("task_id") or row.get("task_status") or where == "review"):
        return _without_task(row, ended, needed, paused)
    status = row.get("task_status")
    if where in ("stopped", CANCELED) or ended:
        if status == "failed":
            return "Left failed" if ended else "Failed", False
        if status == "canceled":
            return "Canceled", False
        if failures.check_stop(task or {}):
            # Its review loop ended on a check that stopped, before any review: no review is unresolved.
            return "Left with a check stopped" if ended else "A check stopped", True
        if task and failures.review_passed(task):
            # Its review passed at its pull request's current commit, and it waits for its merge.
            return "Left with its review passed" if ended else "Review passed", False
        if status == "review_unresolved" and task and not failures.left_findings(task):
            # Its review loop stopped on another cause that left no review's findings, such as a review that gave no
            # verdict: its card says which.
            return "Left with its review stopped" if ended else "Review stopped", False
        if status == "review_unresolved":
            return "Left with its review unresolved" if ended else "Review unresolved", False
        if row.get("refused_reason"):
            return plain_words.issue_next("refused")[0], False
        if ended:
            return "Left unfinished", False
    waits_on = [d for d in row.get("depends_on") or [] if d in by_ref]
    if asks := _asks_first(waits_on, needed):
        return asks, True
    if row.get("task_reason_kind") == PAUSED_KIND:
        return "Paused with its goal: its work is kept", False
    if paused and where == "running":
        return "Pausing: its run stops after this step and keeps its work", False
    if paused and where == "queued":
        return "Paused with its goal", False
    if (row.get("checks") or {}).get("state") == "failed" and where in ("running", "review"):
        doing = _fixing_checks(task)
        return f"Checks failed. Muxxy is {doing}" if doing else "Checks failed", True
    if where == "running":
        return "Running now", False
    if where == "review" and row.get("pr_state") == "merged":
        return "Merged: waiting for the checks on the default branch", False
    if where == "review":
        url = row.get("pr_url") or ""
        return f"In review: pull request #{url.rstrip('/').split('/')[-1]}" if url else "In review", False
    if left := issue_standing.open_waits(row, by_ref):
        return _to_its_left(len(left)), False
    return "Queued: waiting for its turn", False


def _without_task(row: dict, ended: bool, needed: set[str], paused: bool) -> tuple[str, bool]:
    """The line of an open issue with no task, and whether it adds to the card: what moves it next
    (issue_standing.of). A card shows the line when neither its status nor its hold's sentence says it."""
    if row.get("refused_reason"):
        return plain_words.issue_next("refused")[0], False
    standing = row.get("standing")
    if standing is None:
        return "Never started" if ended else "Set aside", False
    if asks := _asks_first(standing.waits_for, needed):
        return asks, True
    held = bool(row.get("held_reason"))
    if standing.mover == issue_standing.ISSUES and not held:
        return _to_its_left(len(standing.waits_for)), False
    if standing.mover == issue_standing.NOBODY:
        return standing.says, True
    return standing.says, not held and _shown_without_task(standing, paused) is None


def _asks_first(waits_for: Iterable[str], needed: set[str]) -> str:
    """The line of an issue that waits on one the list of needs asks about; "" when it waits on none."""
    first = next((ref for ref in waits_for if ref in needed), None)
    return f"Waits on {_short(first)}, which needs you" if first else ""


def _to_its_left(count: int) -> str:
    """The line of an issue that waits on others of its goal."""
    return f"Waits on {count} {'issue' if count == 1 else 'issues'}"


def split_says(states: dict[str, list[str]], paused: bool = False) -> str:
    """An open split issue's line: how many parts it has and how they stand, naming each that needs a person.
    paused: the goal is, so the parts that have not started are paused with it, not waiting to start."""
    total = sum(len(refs) for refs in states.values())
    said = [f"{len(states['done'])} done"] if states["done"] else []
    if states["needs"]:
        said.append(f"{len(states['needs'])} needs you ({', '.join(_short(r) for r in states['needs'])})")
    for state, words in (
        ("at_work", "at work"),
        ("in_review", "in review"),
        ("stopped", "stopped"),
        ("waiting", "paused with the goal" if paused else "waiting to start"),
    ):
        if states[state]:
            said.append(f"{len(states[state])} {words}")
    return f"Split into {total} {'part' if total == 1 else 'parts'}: {', '.join(said)}" if said else "Split"


# The status an open split issue shows, from the column its parts put it in.
_SPLIT_SHOWN = {
    "done": "closed",
    "attention": "needs_you",
    "stopped": "failed",
    "running": "running",
    "review": "in_review",
    "queued": "queued",
}


def shown_of(
    row: dict,
    where: str,
    task: dict | None,
    asked: bool,
    held: str | None,
    split: bool,
    goal_status: str,
) -> str | None:
    """The one status the issue's card, node and row show (shown.py), so no page works a label out itself. Its
    task's, as the Task API serves it; Needs you when the list of needs asks about it; for an open split issue,
    its parts'. In a paused goal nothing unfinished reads as working or waiting its turn. None for an issue with no task
    whose standing no status names, which its card says in words (a hold for its size)."""
    paused = goal_status == "paused"
    if held:
        return "waits_outside"
    if asked:
        return "needs_you"
    if split:
        if paused and where in ("running", "queued"):
            return "pausing" if where == "running" else "paused_with_goal"
        return _SPLIT_SHOWN.get(where, where)
    if task or row.get("task_status"):
        # Worked out here with the goal's status as the planner has it now, by the rule the Task API uses.
        return shown.of_task(task_facts(row, task), goal_status)
    if finished(row):
        return "closed"
    if row.get("refused_reason"):
        return "refused"
    return _shown_without_task(row.get("standing"), paused)


def _shown_without_task(standing: issue_standing.Standing | None, paused: bool) -> str | None:
    """The status an open issue with no task shows, by what moves it next; None when no status names that."""
    by_mover = {issue_standing.PLANNING: PLANNING, issue_standing.BUILD: NOT_BUILT}
    if standing and standing.mover in by_mover:
        return by_mover[standing.mover]
    return PAUSED_KIND if paused else None


# The holds of an issue no plan of its goal decided on (sweep.py, taking_in.py): the issue builder fills in what it
# lacks as the goal takes it in, so Fix with AI is not offered on it.
UNPLANNED_HOLDS = ("after_plan", "size")


def fix_offer(row: dict, held: str | None) -> bool:
    """Whether Fix with AI is offered on the issue: while it is open and its sizing marks something to draft, and
    not for work an outside system holds. Not while its task has not ended either: the run read the issue already,
    so a fix now changes nothing for this work, and a person has no step to take. Once the task ends without a
    merge, the fix can help the next run, so the button comes back. Not for an issue no plan decided on, which
    the issue builder completes itself (UNPLANNED_HOLDS), nor for one that waits for its status, which it completes
    once it is in it."""
    if held or row.get("state") == "closed" or row.get("pr_state") == "merged":
        return False
    if not (row.get("missing") or row.get("doubts")):
        return False
    if not row.get("task_id") and (row.get("held_kind") in UNPLANNED_HOLDS or row.get("waits_for_status")):
        return False
    status = row.get("task_status")
    return not (row.get("task_id") and status and status not in shown.OVER)


def remove_effect(row: dict, task: dict | None) -> dict[str, Any]:
    """What removing the issue from its goal does to its task, as a sentence, and whether its pull request is
    left open (the remove route's `leave_pull_request`)."""
    status = (task or {}).get("status") or row.get("task_status")
    if not row.get("task_id") or not status:
        return {"text": "It is not being built, so nothing is stopped.", "leaves_pull_request": False}
    if status in shown.OVER:
        ended = STATUS_WORDS.get(status, status.replace("_", " "))
        return {"text": f"Its task already ended ({ended}), so nothing is stopped.", "leaves_pull_request": False}
    if row.get("pr_url") or (task or {}).get("pr_url"):
        return {
            "text": "Its task is canceled. Its pull request is open with work done: it stays open on GitHub, for you "
            "to merge or close there.",
            "leaves_pull_request": True,
        }
    if row_stage(row, task) == shown.RUNNING:
        return {
            "text": "Its task is running: the run is stopped and the task canceled. No pull request was opened.",
            "leaves_pull_request": False,
        }
    return {"text": "Its task has not started: it is canceled.", "leaves_pull_request": False}


def removable(row: dict, task: dict | None) -> bool:
    """Whether the issue's box offers the X: it has no task yet, or its task is one the Task API can cancel
    (shown.CANCELABLE). The console keeps no list of statuses of its own."""
    status = (task or {}).get("status") or row.get("task_status")
    return not row.get("task_id") or not status or status in shown.CANCELABLE


def set_aside_retry(row: dict, goal_status: str, held: str | None) -> bool:
    """Whether a set-aside issue offers its button (actions.set_aside_button): the goal goes on without it, and Muxxy never takes it back by
    itself at any autonomy, so trying it again is its owner's. Not while an outside system holds it, and not for an
    issue its goal's approved plan does not cover: Plan again takes that one in (docs/technical-design.md, "Creating a goal")."""
    unplanned = failures.hold_of(row) == "after_plan"
    return bool(row.get("set_aside")) and goal_status in RETRIES_SET_ASIDE and not held and not unplanned


def already_done(row: dict, task: dict | None) -> str | None:
    """Where the issue's work already is, when its task closed because a second model found the work on the base
    branch; None otherwise."""
    status = (task or {}).get("status") or row.get("task_status")
    reason = str((task or {}).get("status_reason") or row.get("task_status_reason") or "")
    recorded = failures.read(reason, (task or {}).get("reason_kind"), (task or {}).get("reason_facts"))
    if status != "closed" or not recorded.already_done:
        return None
    return reason[len(ALREADY_DONE_REASON) :].strip() or None


class Page(NamedTuple):
    """The task page an issue's card goes to (page_of): its address in the console, None when the card opens the panel,
    and the issue's build and newest planning run, "" for none."""

    to: str | None
    build: str
    run: str


def page_of(row: dict, build: str | None, runs: Collection[plans.Run]) -> Page:
    """The task page an issue's card goes to: its build's, else the newest run's that planned it or is planning it. A
    run may plan several issues, so that address names the issue. A split issue has none: its card opens its parts.
    build: its build (membership.builds). runs: the goal's planning runs (plans.runs)."""
    # A review can be replaced and go off the record, so no address names one.
    planned = [run.task_id for run in plans.of_issue(runs, row["ref"]) if run.kind == plans.PLAN_RUN]
    # An issue a person adds to a plan they edited was given to no run. Its standing names the run the plan came from.
    standing = row.get("standing")
    run = planned[-1] if planned else (standing.run if standing else "")
    to = None
    if not replaced(row):
        to = f"/tasks/{build}" if build else f"/tasks/{run}?issue={quote(row['ref'], safe='')}" if run else None
    return Page(to, build or "", run)


def opens(
    row: dict, by_ref: dict[str, dict], says: str, needs: list[dict], asked: dict | None, pages: dict[str, Page]
) -> dict[str, Any]:
    """What an issue's card opens, the one rule every view uses. `to` is the page it goes to (page_of), or None when it
    opens the panel, and `kind` says which:

        parts    it was split and its parts run in its place: the panel lists them, each with the page its card goes to
        task     it has a build, one from before it was planned again too: that task's page
        waiting  it has none: the page of the run that planned it or is planning it (`run`), else the panel

    A waiting one also has what its standing names (issue_standing.of): why it is not built yet in one served sentence,
    the open issues it waits for, and the key of the need that moves it. says: the card's own line, for an issue with no
    standing. asked: the need that asks about it. pages: the page of each of the goal's issues, by ref."""
    page = pages[row["ref"]]
    if replaced(row):
        parts = [
            {
                "ref": ref,
                "task_id": (by_ref.get(ref) or {}).get("task_id"),
                "to": pages[ref].to if ref in pages else None,
            }
            for ref in row.get("split_into") or []
        ]
        return {"kind": "parts", "to": page.to, "parts": parts}
    if page.build:
        return {"kind": "task", "to": page.to, "task_id": page.build}
    standing = row.get("standing")
    said = stuck_said(asked) or (standing.said if standing else row.get("held_said") or plain_words.stated(says))
    need = asked or (all_needs.for_all(standing.action, needs) if standing else None)
    return {
        "kind": "waiting",
        "to": page.to,
        "said": said,
        # The same sentence for a console from before `said`, during a deploy; removed once none reads it.
        "why": said["text"],
        "run": page.run or None,
        "waits_for": list(
            dict.fromkeys((*issue_standing.open_waits(row, by_ref), *(standing.waits_for if standing else ())))
        ),
        "need_key": all_needs.key_of(need) if need else None,
    }


def stuck_said(asked: dict | None) -> dict[str, Any] | None:
    """What the card and the panel of a stuck issue say: its need's sentence (stuck.py), in place of what its hold or
    its standing says comes next, which did not come. None for an issue no such need asks about."""
    if not asked or asked["action"] != all_actions.STUCK_ISSUE:
        return None
    return plain_words.stated(asked["what"])


def place(
    goal: dict, rows: list[dict], tasks: list[dict], needs: list[dict], runs: Collection[plans.Run] = ()
) -> list[dict]:
    """Give each of the goal's issue rows (progress.issues_progress) its decisions: column, says, says_shown, need_ref,
    need_key, at_work, split_in_place, card, opens, held_by_system, fixable, remove_effect, removable, set_aside_retry,
    set_aside_button, already_done and undo_split. needs:
    the goal's needs (needs.of_goal), so the Board's Needs attention and the list of needs are the same. tasks: every
    task the goal made, so an issue planned again opens the build it had. runs: the goal's planning runs (plans.runs):
    an issue with no build opens the newest that planned it, and a need about one marks each issue it was given. The
    row of a stuck issue takes its need's sentence and buttons as its held_said and held_buttons. A row
    in Needs attention loses its `set_aside`, so no page lists it as set aside too. Each row's `standing`, what moves an
    issue with no task next, is read here and taken off the row, so no page works anything out from it."""
    by_id = {task["id"]: task for task in tasks}
    by_ref = {row["ref"]: row for row in rows}
    ended = goal.get("status") in ("met", "canceled")
    status_now = str(goal.get("status") or "")
    paused = status_now == "paused"
    held = {row["ref"]: held_by_system(row, by_id.get(row.get("task_id") or "")) for row in rows}
    # The issues whose task Muxxy holds for something it watches, which no outside system holds.
    watched = {
        ref
        for ref, task in ((row["ref"], by_id.get(row.get("task_id") or "")) for row in rows)
        if task and not held[ref] and all_actions.held_by_muxxy(task)
    }

    def need_of(row: dict) -> dict | None:
        """The need that asks about the row (actions.asks_about)."""
        ref, task_id, given_to = row["ref"], row.get("task_id"), plans.given_to(runs, row["ref"])
        return next((need for need in needs if all_actions.asks_about(need, ref, task_id, given_to)), None)

    asked = {row["ref"]: need_of(row) for row in rows}
    needed = {ref for ref, need in asked.items() if need and not held[ref]}
    builds = membership.builds({row["ref"]: row.get("task_id") for row in rows}, tasks)
    pages = {row["ref"]: page_of(row, builds[row["ref"]], runs) for row in rows}
    for row in rows:
        task = by_id.get(row.get("task_id") or "")
        system = held[row["ref"]]
        where = column(row, by_ref, asked[row["ref"]] is not None, system, needed, paused, row["ref"] in watched)
        if where == "attention":
            # The list of needs asks about it, as it does of what a goal that got nothing done set aside
            # (actions.py). So it is on the Board with its button, and is not listed again under Set aside:
            # the page's count of what needs its owner and the Board's Needs attention are the same issues.
            row["set_aside"] = None
        open_split = row.get("state") != "closed" and row.get("pr_state") != "merged" and replaced(row)
        states = parts_of(row, by_ref, needed) if open_split else None
        fixable = fix_offer(row, system)
        # The ref whose need this card offers: a split issue offers its part's.
        need_ref = states["needs"][0] if states and states["needs"] else None
        offered = asked[need_ref or row["ref"]]
        said = (
            Line(split_says(states, paused))
            if states
            else line(row, where, by_ref, asked[row["ref"]], system, ended, task, needed, paused)
        )
        if stuck := stuck_said(asked[row["ref"]]):
            row.update({"held_said": stuck, "held_buttons": (asked[row["ref"]] or {})["held_buttons"]})
        elif (standing := row.get("standing")) and row.get("held_reason"):
            # The hold's card says what its panel says: what moves it next, in the hold's own sentence when it has one.
            row["held_said"] = standing.said
        row.update(
            {
                # When the card last changed: its task's last status change, else (kept by the caller) its link's.
                "changed_at": (task.get("status_changed_at") if task else None) or row.get("changed_at"),
                "column": where,
                "says": said.text,
                # Whether its card shows that line under its status: only when it adds to the status.
                "says_shown": said.more,
                "need_ref": need_ref,
                # That need's key, the one the list serves (needs.key_of): a page finds the card's need by it, and
                # keeps no rule of its own for which need asks about which issue.
                "need_key": all_needs.key_of(offered) if offered else None,
                "shown": shown_of(
                    row,
                    where,
                    task,
                    asked[row["ref"]] is not None and not system,
                    system,
                    bool(open_split),
                    status_now,
                )
                # A split issue is Pausing only while a part's run is finishing its step.
                if not (
                    open_split and status_now == "paused" and where == "running" and not (states or {}).get("at_work")
                )
                else "paused_with_goal",
                # A model works on its task now: its run, a review or a fix round (shown.working), in whichever
                # column its stage puts it. Its card shows the live line, and the goal page streams it.
                "at_work": shown.working(task_facts(row, task)) if (task or row.get("task_status")) else False,
                "split_in_place": replaced(row),
                # Whether the issue gets a card: a split issue's parts run in its place, so it gets none.
                "card": has_card(row),
                "opens": opens(row, by_ref, said.text, needs, asked[row["ref"]], pages),
                "held_by_system": system,
                "fixable": fixable,
                "remove_effect": remove_effect(row, task),
                "removable": removable(row, task),
                "set_aside_retry": set_aside_retry(row, goal.get("status") or "", system),
                "set_aside_button": all_actions.set_aside_button(row),
                "already_done": already_done(row, task),
                # Whether its card offers Undo split, and what it says (splits.undo_offer).
                "undo_split": splits.undo_offer(row, by_ref) if open_split and not ended else None,
            }
        )
    for row in rows:
        row.pop("standing", None)
    return rows


# The stage a goal's own task is for, as its card names it (the goal's stages: planner/goal_types.py).
OWN_STAGES = {task_kinds.DOCUMENT_REVIEW: "Review", task_kinds.DOCUMENT_FIX: "Improve", task_kinds.PLAN_REVIEW: "Plan"}


def own_stage(task: dict) -> str:
    """The stage a task of the goal's own is for: Review, Improve or Plan; Task for any other."""
    return OWN_STAGES.get(task_kinds.of(task)) or ("Plan" if task.get("task_type") == "plan" else "Task")


def own_link(task: dict) -> dict:
    """An issue link for a task of the goal that no issue's card holds (a document's review, a planning run, a plan's
    review), so progress.issues_progress and `place` decide its card as they do an issue's. Its ref is `task:<id>`."""
    return {
        "ref": f"task:{task['id']}",
        "title": task.get("title"),
        "repo": task.get("repo") or "",
        "state": "closed" if task.get("status") == "closed" else "open",
        "task_id": task["id"],
    }


def own_tasks(
    tasks: list[dict], linked: set[str], runs: Collection[plans.Run] = (), held: Collection[str] = ()
) -> list[dict]:
    """The goal's tasks that get a card of their own: its tasks, less those an issue's card shows (linked: their ids)
    and the planning runs, with the reviews of their plans, that their issues' cards open (page_of). A run keeps its
    card when it was given no issue, or one the goal has no link for yet. runs: the goal's (plans.runs). held: the
    issues given to them that the goal has or had a link for, so a run's card stays away once its issue is split or
    left out. The Spend tab lists every task of the goal, these runs too."""
    opened = {run.task_id for run in runs if run.given and all(ref in held for ref in run.given)}
    return [t for t in tasks if t["id"] not in linked and t["id"] not in opened]
