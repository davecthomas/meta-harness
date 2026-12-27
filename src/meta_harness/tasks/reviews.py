"""A task's review rounds on its pull request, from the events its RunTask workflow recorded.

Each round posts its review (`pull_request_reviewed`: round, verdict,
reviewer, reviewed commit, review URL) after the review run submitted it
(the harness's `review_submitted`: verdict, summary, findings). A round's is
the last one submitted before it was posted: other runs submit verdicts too,
such as a security review (run_service/security_review.py). What came next is read from what the workflow recorded
after the round: a fix run, the merge, or the task's end.

Each finding has an id, its round and its number in that round's list
(`2.3`), and an outcome: `dismissed` by an operator (`finding_dismissed`),
else `fixed` or `not_fixed` as the next round's reviewer judged it
(`finding_resolved`), else none: never judged.
"""

from typing import Any

from meta_harness import call_provenance

REVIEW_EVENT_TYPES = (
    "review_submitted",
    "pull_request_reviewed",
    "attempt_finished",
    "pull_request_merged",
    "finding_dismissed",
    "finding_resolved",
)
# What the Reviews tab reads: the rounds, and what the writing pass changed in each round's words.
SHOWN_EVENT_TYPES = (*REVIEW_EVENT_TYPES, "writing_checked")


def outcome(dismissed: dict, judged: dict, round_no: int, n: int) -> str | None:
    """What became of a finding: an operator's dismissal stands over a reviewer's judgment. None: never judged."""
    if (round_no, n) in dismissed:
        return "dismissed"
    return judged.get((round_no, n))


def submissions(posted: list[dict[str, Any]], submitted: list[dict[str, Any]]) -> list[dict[str, Any] | None]:
    """Each posted round's own submitted review, in the order the rounds are given: the last one submitted
    after the round before it was posted and before it was. None for a round with none there."""
    found: dict[int, dict[str, Any] | None] = {}
    since = 0
    for position in sorted(e["position"] for e in posted):
        between = [e for e in submitted if since <= e["position"] < position]
        found[position] = max(between, key=lambda e: e["position"]) if between else None
        since = position
    return [found[e["position"]] for e in posted]


def rounds(task: dict[str, Any], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The task's review rounds, oldest first, each with what came next."""
    ordered = sorted(events, key=lambda e: e["position"])
    submitted = [e for e in ordered if e["event_type"] == "review_submitted"]
    posted = sorted(
        (e for e in ordered if e["event_type"] == "pull_request_reviewed"), key=lambda e: e["payload"]["round"]
    )
    # Each dismissal by an operator, by round and finding number (from 1): the newest for a finding stands.
    dismissed: dict[tuple[int, int], dict[str, Any]] = {}
    for event in ordered:
        if event["event_type"] == "finding_dismissed":
            payload = event["payload"] or {}
            dismissed[(payload.get("round"), payload.get("finding"))] = {
                "by": event.get("actor"),
                "reason": payload.get("reason") or "",
            }
    # The next round's reviewer's judgment of each finding, by round and number: the newest stands.
    judged: dict[tuple[int, int], str] = {}
    for event in ordered:
        if event["event_type"] == "finding_resolved":
            payload = event["payload"] or {}
            judged[(payload.get("round"), payload.get("finding"))] = payload.get("outcome")
    # Each round's words as its pull request shows them: the writing pass's rewrite of each text it changed.
    plain: dict[Any, dict[str, str]] = {}
    for event in ordered:
        payload = event["payload"] or {}
        if event["event_type"] == "writing_checked" and payload.get("kind") == "review":
            plain.setdefault(payload.get("round"), {}).update(
                {c["before"]: c["after"] for c in payload.get("changes") or [] if c.get("before")}
            )
    shown = []
    for index, (review, own) in enumerate(zip(posted, submissions(posted, submitted))):
        body = (own or {}).get("payload") or {}
        said = plain.get(review["payload"]["round"], {})
        run_id = (own or {}).get("run_id")
        # What a round led to is what happened before the next round, not anything later in the task.
        until = posted[index + 1]["position"] if index + 1 < len(posted) else None
        after = [e for e in ordered if e["position"] > review["position"] and (until is None or e["position"] < until)]
        shown.append(
            {
                "round": review["payload"]["round"],
                "verdict": review["payload"]["verdict"],
                "reviewer": review["payload"].get("reviewer"),
                "head_sha": review["payload"].get("head_sha"),
                "summary": said.get(body.get("summary") or "", body.get("summary") or ""),
                "findings": [
                    {
                        "n": n,
                        "path": f.get("path"),
                        "line": f.get("line"),
                        "body": said.get(str(f.get("body") or ""), f.get("body", "")),
                        "dismissed": dismissed.get((review["payload"]["round"], n)),
                        "id": f"{review['payload']['round']}.{n}",
                        "outcome": outcome(dismissed, judged, review["payload"]["round"], n),
                    }
                    for n, f in enumerate(body.get("findings") or [], 1)
                ],
                "review_url": review["payload"].get("review_url"),
                "reviewed_at": review.get("time_utc"),
                "run_id": run_id,
                "provenance": call_provenance.shown(body.get("call")),
                "next": _next(task, review, after, is_last=index == len(posted) - 1),
            }
        )
    return shown


def _next(task: dict, review: dict, after: list[dict], is_last: bool) -> dict[str, Any]:
    """What the round led to: a fix run, the merge, waiting on an operator, or the loop's end."""
    fix = next(
        (e for e in after if e["event_type"] == "attempt_finished" and (e["payload"] or {}).get("tier") == "fix"), None
    )
    if review["payload"]["verdict"] == "changes" and fix:
        return {"kind": "fix", "run_id": fix.get("run_id"), "attempt": fix["payload"].get("attempt")}
    if any(e["event_type"] == "pull_request_merged" for e in after):
        return {"kind": "merged"}
    if not is_last:
        # A clean round is reviewed again when the pull request's head changed before it could merge.
        return {"kind": "reviewed_again"}
    if task["status"] == "ready":
        return {"kind": "waiting", "reason": task.get("status_reason")}
    if task["status"] in ("review_unresolved", "failed", "canceled", "closed"):
        return {"kind": "ended", "reason": task.get("status_reason")}
    return {"kind": "under_way"}
