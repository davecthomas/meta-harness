"""What a goal's document went through, in words: each review, what it found, and what Muxxy did about it.

The goal's page heads its Document review section with this, in place of a count of findings by kind: "The first
review found 5 problems. Muxxy fixed all 5 in pull request #1852. The second review found no new problems." Each
review is one round of the goal's document review (document_review.py, one row per version, a finding's id naming
its round), and each fix is the one filed for that round (document_fix.py). GET /v1/goals/{id}/document-review serves
it beside the review (document_flow.py), with the fix's pull requests to link.

A fix whose pull request waits for its owner's merge says so, as the goal's needs ask for it (needs.py), and the
problems a goal went on with past its review are the ones its owner accepted (`accepted`).
"""

import logging
import re
from typing import Any

from meta_harness import db, errors, said
from meta_harness.planner import actions, document_fix, document_review, goal_types, review_run, store

log = logging.getLogger("meta_harness.planner")

# A document finding's id: d<round>-<n> (document_review.Document.parse).
_ROUND = re.compile(r"^d(\d+)-")


def _round_of(finding: dict[str, Any]) -> int | None:
    """The round of the review that found the finding, from its id, or None for an id of another shape."""
    found = _ROUND.match(str(finding.get("id") or ""))
    return int(found[1]) if found else None


def told(
    found: list[dict[str, Any]],
    fixes: list[document_fix.Fix],
    accepted: bool = False,
    merging: frozenset[str] = frozenset(),
) -> dict[str, Any] | None:
    """What the goal's document went through: `says`, a sentence for each review and for the fix filed for it, then
    what is still open, and `pulls`, the number and address of each fix's pull request it names. found: the goal's
    review rows, oldest first (document_review.rows). fixes: its fixes (document_fix.rows). accepted: its owner
    accepted the document with what is still open (`accepted`). merging: the tasks of the fixes whose pull request
    waits for its owner's merge (`merging`). None before any review."""
    if not found:
        return None
    rounds: dict[int, dict[str, Any]] = {}
    for row in found:
        rounds[int(row["round"])] = {
            "state": str(row["state"]),
            "started": bool(row.get("task_id")),
            "why": str(row.get("summary") or ""),
        }
    findings = review_run.findings_of(found)
    by_round: dict[int, list[dict[str, Any]]] = {}
    for finding in findings:
        at = _round_of(finding)
        if at is not None:
            by_round.setdefault(at, []).append(finding)
            # A version reviewed again keeps one row, whose round is its newest: an earlier round of it finished.
            rounds.setdefault(at, {"state": "done", "started": True, "why": ""})
    # Each finding by every id a review gave it, so one a fix was given under two ids counts once (review_run.once).
    by_id = {each: finding for finding in findings for each in review_run.ids_of(finding)}
    by_fix = {fix.round: fix for fix in fixes}
    sentences: list[str] = []
    pulls: list[dict[str, Any]] = []
    for at, number in enumerate(sorted(rounds)):
        review = rounds[number]
        sentences.append(
            said.review_told(at, review["state"], review["started"], review["why"], len(by_round.get(number, [])))
        )
        fix = by_fix.get(number)
        if fix is None:
            continue
        pull = said.pull_number(fix.pr_url)
        given = {str(by_id[i]["id"]) if i in by_id else i for i in fix.finding_ids}
        fixed = sum(1 for i in given if i in by_id and by_id[i]["status"] in (review_run.FIXED, review_run.REVISED))
        if line := said.fix_told(fix.state, pull, fixed, len(given), fix.task_id in merging):
            sentences.append(line)
            if pull is not None:
                pulls.append({"number": pull, "url": fix.pr_url})
    blocking = len(review_run.blocking(findings))
    advice = sum(1 for f in findings if f.get("status") == review_run.OPEN and f.get("severity") == review_run.ADVICE)
    if still := said.still_open(blocking, advice, accepted):
        sentences.append(still)
    return {"says": " ".join(sentences), "pulls": pulls}


def accepted(goal: dict[str, Any]) -> bool:
    """Whether the goal's owner accepted its document as it is: it stopped after its review or its improvement as
    accepted, or it went on past them, which a review with a problem that blocks lets it do only by its owner's
    Accept as it is. A goal still reviewing or fixing its document, canceled there included, accepted nothing."""
    if goal_types.ending(goal) == goal_types.ACCEPTED:
        return True
    return goal_types.stage_and_ending(goal)["stage"] not in goal_types.KEPT_STAGES


def merging(goal_id: str, fixes: list[document_fix.Fix], tasks: Any) -> frozenset[str]:
    """The tasks of the goal's fixes whose pull request waits for its owner's merge: those the goal's needs ask to
    merge (needs.py, the one rule). Read only while a fix with a pull request is under way. Empty when the Task API
    does not answer: the story then says the fix is under way."""
    under_way = {fix.task_id for fix in fixes if fix.state == document_fix.RUNNING and fix.pr_url and fix.task_id}
    if not under_way:
        return frozenset()
    # needs reads the stages, whose routes tell this story: read when asked.
    from meta_harness.planner import needs

    try:
        _, asked = needs.by_id(goal_id, tasks)
    except errors.OutsideError as err:  # the Task API did not answer: the story is told without it
        log.warning(
            "could not read the needs for goal %s's document story: %s", goal_id, err, extra={"problem": "outside"}
        )
        return frozenset()
    return frozenset(
        str(need["task_id"])
        for need in asked
        if need.get("action") == actions.MERGE and need.get("task_id") in under_way
    )


def of(goal_id: str, tasks: Any = None) -> dict[str, Any] | None:
    """What the goal's document went through (told), read from the goal, its reviews and its fixes. tasks: the Task
    API client, which tells a fix whose pull request waits for its owner's merge; None tells none."""
    with db.session(autocommit=True) as conn:
        goal = store.get(conn, goal_id)
    fixes = document_fix.rows(goal_id)
    waits = merging(goal_id, fixes, tasks) if tasks is not None else frozenset()
    return told(document_review.rows(goal_id), fixes, accepted(goal), waits)
