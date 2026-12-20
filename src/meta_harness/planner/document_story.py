"""What a goal's document went through, in words: each review, what it found, and what Muxxy did about it.

The goal's page heads its Document review section with this, in place of a count of findings by kind: "The first
review found 5 problems. Muxxy fixed all 5 in pull request #1852. The second review found no new problems." Each
review is one round of the goal's document review (document_review.py, one row per version, a finding's id naming
its round), and each fix is the one filed for that round (document_fix.py). GET /v1/goals/{id}/document-review serves
it beside the review (document_flow.py), with the fix's pull requests to link.
"""

import re
from typing import Any

from meta_harness import said
from meta_harness.planner import document_fix, document_review, review_run

# A document finding's id: d<round>-<n> (document_review.Document.parse).
_ROUND = re.compile(r"^d(\d+)-")


def _round_of(finding: dict[str, Any]) -> int | None:
    """The round of the review that found the finding, from its id, or None for an id of another shape."""
    found = _ROUND.match(str(finding.get("id") or ""))
    return int(found[1]) if found else None


def told(found: list[dict[str, Any]], fixes: list[document_fix.Fix]) -> dict[str, Any] | None:
    """What the goal's document went through: `says`, a sentence for each review and for the fix filed for it, then
    what is still open, and `pulls`, the number and address of each fix's pull request it names. found: the goal's
    review rows, oldest first (document_review.rows). fixes: its fixes (document_fix.rows). None before any review."""
    if not found:
        return None
    rounds: dict[int, dict[str, Any]] = {}
    for row in found:
        rounds[int(row["round"])] = {
            "state": str(row["state"]),
            "started": bool(row.get("task_id")),
            "why": str(row.get("summary") or ""),
        }
    findings = [finding for row in found for finding in row["findings"]]
    by_round: dict[int, list[dict[str, Any]]] = {}
    for finding in findings:
        at = _round_of(finding)
        if at is not None:
            by_round.setdefault(at, []).append(finding)
            # A version reviewed again keeps one row, whose round is its newest: an earlier round of it finished.
            rounds.setdefault(at, {"state": "done", "started": True, "why": ""})
    status = {str(finding.get("id")): finding.get("status") for finding in findings}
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
        given = len(fix.finding_ids)
        fixed = sum(1 for i in fix.finding_ids if status.get(i) in (review_run.FIXED, review_run.REVISED))
        if line := said.fix_told(fix.state, pull, fixed, given):
            sentences.append(line)
            if pull is not None:
                pulls.append({"number": pull, "url": fix.pr_url})
    blocking = len(review_run.blocking(findings))
    advice = sum(1 for f in findings if f.get("status") == review_run.OPEN and f.get("severity") == review_run.ADVICE)
    if still := said.still_open(blocking, advice):
        sentences.append(still)
    return {"says": " ".join(sentences), "pulls": pulls}


def of(goal_id: str) -> dict[str, Any] | None:
    """What the goal's document went through (told), read from its reviews and its fixes."""
    return told(document_review.rows(goal_id), document_fix.rows(goal_id))
